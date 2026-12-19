"""PowerShell, for what no typed tool covers. Classified by PowerShell's own parser before it runs.

The command is parsed (not executed) with `System.Management.Automation.Language.Parser`,
aliases are resolved, and every command, redirection, dynamic invocation and .NET
call is listed. Then:

- READ        every command is on the read-only allowlist; no redirection, dynamic
              invocation or static .NET call
- DESTRUCTIVE anything else that is not denied: unknown commands, writes, redirections
- SYSTEM      denied outright: arbitrary code execution, disk/boot/registry/service tools,
              encoded commands, HKLM, elevation, or a command that does not parse

Typed tools are preferred; the model is told so in the description.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from typing import Any

from jarvis.tools.base import RiskTier, Tool, ToolError, ToolResult
from jarvis.tools.winutil import UTF8_PREAMBLE, run_powershell

READ_VERBS = {
    "get", "test", "measure", "select", "where", "sort", "format", "compare", "group", "resolve", "convertto",
    "convertfrom", "find", "out", "join", "split",
}  # fmt: skip
READ_COMMANDS = {
    "foreach-object", "write-output", "out-string", "out-null", "select-string", "get-content",
}  # fmt: skip
NOT_READ = {"out-file", "get-credential", "find-package", "find-module"}  # writes, prompts, or network
DENY_COMMANDS = {
    "invoke-expression", "invoke-command", "start-job", "set-executionpolicy", "format-volume", "clear-disk",
    "initialize-disk", "remove-partition", "set-partition", "stop-computer", "restart-computer", "new-service",
    "set-service", "remove-service", "add-mppreference", "set-mppreference", "disable-computerrestore",
    "enable-psremoting", "new-localuser", "add-localgroupmember", "set-localuser", "remove-localuser",
    "register-scheduledtask", "invoke-cimmethod", "invoke-wmimethod", "add-type", "start-bitstransfer",
    "bcdedit", "bcdedit.exe", "diskpart", "diskpart.exe", "format", "format.com", "reg", "reg.exe", "regedit",
    "schtasks", "schtasks.exe", "sc", "sc.exe", "netsh", "netsh.exe", "vssadmin", "vssadmin.exe", "cipher",
    "takeown", "icacls", "wmic", "shutdown", "shutdown.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe",
    "cmd", "cmd.exe", "rundll32", "mshta", "certutil", "bitsadmin", "msiexec",
}  # fmt: skip
DENY_TEXT = re.compile(
    r"-enc(odedcommand)?\b|HKLM:|HKEY_LOCAL_MACHINE|-verb\s+runas|DownloadString|DownloadFile|FromBase64String",
    re.IGNORECASE,
)
SAFE_METHODS = {
    "tostring", "trim", "trimstart", "trimend", "split", "replace", "toupper", "tolower", "substring", "contains",
    "startswith", "endswith", "gettype", "equals", "padleft", "padright", "indexof", "round", "floor", "ceiling",
    "abs", "max", "min", "addays", "adddays", "addhours", "addminutes", "join", "format",
}  # fmt: skip

CLASSIFY = r"""
$errs = $null; $tokens = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput($env:JARVIS_PS, [ref]$tokens, [ref]$errs)
$cmds = @(); $dynamic = 0
foreach ($c in $ast.FindAll({ $args[0] -is [System.Management.Automation.Language.CommandAst] }, $true)) {
  $n = $c.GetCommandName()
  if (-not $n) { $dynamic++; continue }
  $info = Get-Command $n -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($info -and $info.CommandType -eq 'Alias' -and $info.Definition) { $n = $info.Definition }
  $cmds += $n
}
$redir = @($ast.FindAll({ $args[0] -is [System.Management.Automation.Language.FileRedirectionAst] }, $true)).Count
$members = @(); $L = [System.Management.Automation.Language.InvokeMemberExpressionAst]
foreach ($m in $ast.FindAll({ $args[0] -is $L }, $true)) {
  $members += [pscustomobject]@{ name = "$($m.Member)"; static = [bool]$m.Static }
}
[pscustomobject]@{ errors = @($errs).Count; commands = $cmds; redirections = $redir; dynamic = $dynamic;
  members = $members } | ConvertTo-Json -Compress -Depth 4
"""


@lru_cache(maxsize=256)
def analyse(command: str) -> dict[str, Any]:
    proc = run_powershell(CLASSIFY, timeout_s=15, env={"JARVIS_PS": command})
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return {"errors": 1, "commands": [], "redirections": 0, "dynamic": 0, "members": []}
    for key in ("commands", "members"):
        value = data.get(key) or []
        data[key] = [v for v in (value if isinstance(value, list) else [value]) if v]
    return data


def _is_read_command(name: str) -> bool:
    low = name.lower()
    if low in NOT_READ:
        return False
    if low in READ_COMMANDS:
        return True
    verb = low.split("-", 1)[0] if "-" in low else ""
    return verb in READ_VERBS


def classify(command: str) -> tuple[RiskTier, str]:
    """Tier and a short reason."""
    if DENY_TEXT.search(command):
        return RiskTier.SYSTEM, "uses an encoded command, HKLM, elevation or a download"
    info = analyse(command)
    if info["errors"]:
        return RiskTier.SYSTEM, "does not parse"
    # Order matters: every check that can refuse runs before anything can say READ.
    denied = sorted({c for c in info["commands"] if c.lower() in DENY_COMMANDS})
    if denied:
        return RiskTier.SYSTEM, f"uses {', '.join(denied)}"
    if info["dynamic"]:
        return RiskTier.SYSTEM, "invokes a command chosen at run time"
    if info["redirections"]:
        return RiskTier.DESTRUCTIVE, "writes output to a file"
    unsafe_members = [m["name"] for m in info["members"] if m.get("static") or m["name"].lower() not in SAFE_METHODS]
    if unsafe_members:
        return RiskTier.DESTRUCTIVE, f"calls .NET methods {', '.join(sorted(set(unsafe_members)))}"
    writes = sorted({c for c in info["commands"] if not _is_read_command(c)})
    if writes:
        return RiskTier.DESTRUCTIVE, f"runs {', '.join(writes)}"
    if not info["commands"]:
        return RiskTier.READ, "expression only"
    return RiskTier.READ, "read-only commands"


class RunPowerShell(Tool):
    name = "run_powershell"
    description = (
        "Run a PowerShell command when no other tool fits (e.g. disk space, IP address, installed programs, uptime). "
        "Prefer read-only Get-* commands. Commands that change things need the user's confirmation; system-level "
        "commands are refused. Not for web pages: use browser_open and browser_read."
    )
    parameters = {
        "type": "object",
        "properties": {"command": {"type": "string", "description": "A single PowerShell command or pipeline"}},
        "required": ["command"],
    }
    risk = RiskTier.READ
    TIMEOUT_S = 30

    def risk_for(self, args: dict[str, Any]) -> RiskTier:
        return classify(args.get("command", ""))[0]

    def describe_call(self, args: dict[str, Any]) -> str:
        tier, reason = classify(args.get("command", ""))
        return f"run PowerShell `{args.get('command')}` ({reason})"

    def run(self, args: dict[str, Any]) -> ToolResult:
        command = args["command"]
        try:
            proc = run_powershell(
                UTF8_PREAMBLE + f"& {{ {command} }} | Out-String -Width 160", timeout_s=self.TIMEOUT_S
            )
        except Exception as exc:  # TimeoutExpired, OSError
            raise ToolError(f"PowerShell did not finish: {type(exc).__name__}") from exc
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        if proc.returncode != 0 or (err and not out):
            return ToolResult(False, f"Error: {err[:1500] or 'exit code ' + str(proc.returncode)}")
        return ToolResult(True, out[:3500] or "(no output)")


TOOLS = [RunPowerShell()]
