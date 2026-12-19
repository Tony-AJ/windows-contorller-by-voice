"""Admin actions: shut down or restart, install or uninstall apps (winget), start or stop services, firewall on/off.

Each changing tool is marked `admin = True`. The agent runs it only after the owner passes the admin gate (spoken
yes, then random digits in the owner's voice, or the typed password) - see jarvis/security/admin_gate.py and
docs/adr/0015. Without a gate they stay denied, as every SYSTEM-tier call always was.

Commands are fixed templates. Model-supplied values are checked against strict patterns and passed as separate
arguments or through environment variables, never pasted into a command line. Elevation always goes through the
normal Windows UAC prompt; Jarvis never bypasses it and never stores admin credentials.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from typing import Any

from jarvis.tools.base import RiskTier, Tool, ToolError, ToolResult

NO_WINDOW = 0x08000000
PACKAGE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+_-]{1,99}$")
SERVICE_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
# Stopping these would weaken security or break Windows itself; the firewall has its own tool.
PROTECTED_SERVICES = {
    s.lower()
    for s in (
        "WinDefend", "WdNisSvc", "Sense", "SecurityHealthService", "wscsvc", "mpssvc", "BFE", "EventLog", "RpcSs",
        "RpcEptMapper", "DcomLaunch", "LSM", "SamSs", "Winmgmt", "CryptSvc", "ProfSvc", "gpsvc", "Power", "Schedule",
        "TrustedInstaller", "wuauserv", "Appinfo", "UserManager", "CoreMessagingRegistrar", "BrokerInfrastructure",
        "SystemEventsBroker", "StateRepository", "nsi", "Dhcp", "Dnscache", "AudioSrv", "AudioEndpointBuilder",
        "PlugPlay", "Themes", "SgrmBroker", "VaultSvc", "KeyIso", "EFS", "WinHttpAutoProxySvc",
    )
}  # fmt: skip
PROFILES = {"all": "allprofiles", "domain": "domainprofile", "private": "privateprofile", "public": "publicprofile"}


def _run(argv: list[str], timeout: float = 60, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, creationflags=NO_WINDOW, env={**os.environ, **(env or {})})  # fmt: skip
    except subprocess.TimeoutExpired as exc:
        raise ToolError(f"{argv[0]} took longer than {int(timeout)} s") from exc
    except FileNotFoundError as exc:
        raise ToolError(f"{argv[0]} is not available on this PC") from exc


ELEVATE = (
    "$ErrorActionPreference='Stop'; $a = $env:JARVIS_ELEVATE_ARGS | ConvertFrom-Json; "
    "try { $p = Start-Process -FilePath $env:JARVIS_ELEVATE_EXE -ArgumentList $a -Verb RunAs -WindowStyle Hidden "
    "-Wait -PassThru; exit $p.ExitCode } catch { if ($_.Exception.Message -match 'cancel') { exit 1223 }; "
    "Write-Error $_; exit 9999 }"
)


def run_elevated(exe: str, args: list[str], timeout: float = 300) -> int:
    """Run exe with args as administrator. Windows shows its UAC prompt; returns the exit code (1223 = declined)."""
    proc = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ELEVATE], timeout,
                {"JARVIS_ELEVATE_EXE": exe, "JARVIS_ELEVATE_ARGS": json.dumps(args)})  # fmt: skip
    if proc.returncode == 1223:
        raise ToolError("the Windows admin prompt (UAC) was declined, so nothing changed")
    if proc.returncode == 9999:
        raise ToolError("could not start the admin process: " + (proc.stderr.strip().splitlines() or ["?"])[-1])
    return proc.returncode


def _tail(text: str, lines: int = 6) -> str:
    lines_in = [ln.strip() for ln in text.replace("\r", "\n").splitlines()]
    keep = [ln for ln in lines_in if ln and not set(ln) <= set("-\\|/ ")]  # drop winget's spinner and bars
    return "\n".join(keep[-lines:])


class AdminTool(Tool):
    admin = True
    risk = RiskTier.SYSTEM


# ---- power ----------------------------------------------------------------------------------------------------


class PowerOff(AdminTool):
    name = "shutdown_pc"
    description = (
        "Shut down or restart the computer after a delay (default 60 s, so it can be cancelled with undo). "
        "Admin action: the owner is verified first."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["shutdown", "restart"]},
            "delay_s": {"type": "integer", "minimum": 30, "maximum": 3600, "description": "seconds before it happens"},
        },
        "required": ["action"],
    }

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"{args['action']} the computer in {args.get('delay_s', 60)} seconds"

    def run(self, args: dict[str, Any]) -> ToolResult:
        delay = int(args.get("delay_s", 60))
        flag = "/r" if args["action"] == "restart" else "/s"
        proc = _run(["shutdown", flag, "/t", str(delay), "/c", f"Jarvis: {args['action']} requested by the owner."])
        if proc.returncode != 0:
            raise ToolError(_tail(proc.stdout + proc.stderr) or f"shutdown failed ({proc.returncode})")
        return ToolResult(True, f"The computer will {args['action']} in {delay} seconds. Say 'undo' to cancel.",
                          undo={"cancel": True})  # fmt: skip

    def undo(self, undo: dict[str, Any]) -> ToolResult:
        proc = _run(["shutdown", "/a"])
        if proc.returncode != 0:
            return ToolResult(False, "Nothing to cancel (it may already be too late).")
        return ToolResult(True, "Cancelled the shutdown/restart.")


# ---- apps (winget) ----------------------------------------------------------------------------------------------

WINGET_COMMON = ["--accept-source-agreements", "--disable-interactivity"]


def _package_id(args: dict[str, Any]) -> str:
    pid = str(args.get("package_id", "")).strip()
    if not PACKAGE_ID.match(pid):
        raise ToolError("package_id must be an exact winget id such as Mozilla.Firefox (use find_package first)")
    return pid


class FindPackage(Tool):
    name = "find_package"
    description = (
        "Search the winget catalogue for an app to install, or (installed=true) the apps already installed, "
        "to get the exact package id that install_app / uninstall_app need."
    )
    parameters = {
        "type": "object",
        "properties": {"query": {"type": "string"}, "installed": {"type": "boolean"}},
        "required": ["query"],
    }

    def run(self, args: dict[str, Any]) -> ToolResult:
        query = str(args["query"]).strip()[:80]
        if not query:
            raise ToolError("query is empty")
        verb = ["list"] if args.get("installed") else ["search", "--source", "winget"]
        proc = _run(["winget", *verb, "--query", query, *WINGET_COMMON], timeout=90)
        lines = [ln.rstrip() for ln in proc.stdout.replace("\r", "\n").splitlines()]
        start = next((i for i, ln in enumerate(lines) if ln.startswith("Name")), None)
        if start is None:
            return ToolResult(True, f"No package matched {query!r}.")
        table = [ln for ln in lines[start:] if ln.strip() and not set(ln.strip()) <= {"-"}][:16]
        return ToolResult(True, "\n".join(table))


class InstallApp(AdminTool):
    name = "install_app"
    description = "Install an app with winget by its exact package id (find it with find_package). Admin action."
    parameters = {"type": "object", "properties": {"package_id": {"type": "string"}}, "required": ["package_id"]}
    supersedes = ("run_powershell",)

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"install the app {args.get('package_id')} with winget"

    def run(self, args: dict[str, Any]) -> ToolResult:
        pid = _package_id(args)
        show = _run(["winget", "show", "--id", pid, "--exact", "--source", "winget", *WINGET_COMMON], timeout=90)
        if show.returncode != 0:
            raise ToolError(f"winget has no package with the id {pid} (use find_package)")
        proc = _run(["winget", "install", "--id", pid, "--exact", "--source", "winget", "--accept-package-agreements",
                     *WINGET_COMMON], timeout=1800)  # fmt: skip
        out = _tail(proc.stdout + proc.stderr)
        if proc.returncode != 0:
            raise ToolError(f"install of {pid} failed: {out}")
        return ToolResult(True, f"Installed {pid}.\n{out}", data={"package_id": pid})


class UninstallApp(AdminTool):
    name = "uninstall_app"
    description = (
        "Uninstall an app with winget by its exact package id (find it with find_package installed=true). Admin action."
    )
    parameters = {"type": "object", "properties": {"package_id": {"type": "string"}}, "required": ["package_id"]}

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"uninstall the app {args.get('package_id')}"

    def run(self, args: dict[str, Any]) -> ToolResult:
        pid = _package_id(args)
        proc = _run(["winget", "uninstall", "--id", pid, "--exact", *WINGET_COMMON], timeout=1800)
        out = _tail(proc.stdout + proc.stderr)
        if proc.returncode != 0:
            raise ToolError(f"uninstall of {pid} failed: {out}")
        return ToolResult(True, f"Uninstalled {pid}.\n{out}", data={"package_id": pid})


# ---- services ---------------------------------------------------------------------------------------------------

SERVICE_QUERY = (
    "$s = Get-Service -Name $env:JARVIS_SERVICE -ErrorAction SilentlyContinue; "
    "if (-not $s) { $s = Get-Service -DisplayName $env:JARVIS_SERVICE -ErrorAction SilentlyContinue }; "
    "$s | Select-Object -First 5 Name, DisplayName, @{n='Status';e={\"$($_.Status)\"}}, "
    "@{n='StartType';e={\"$($_.StartType)\"}} | ConvertTo-Json -Compress"
)


def find_services(name: str) -> list[dict[str, str]]:
    name = name.strip()[:100]
    if not name or any(c in name for c in "*?[]`$"):
        raise ToolError("give the service's name or display name, without wildcards")
    argv = ["powershell", "-NoProfile", "-NonInteractive", "-Command", SERVICE_QUERY]
    proc = _run(argv, env={"JARVIS_SERVICE": name})
    text = proc.stdout.strip()
    if not text:
        return []
    found = json.loads(text)
    return found if isinstance(found, list) else [found]


class ServiceStatus(Tool):
    name = "service_status"
    description = "Show a Windows service's status and start type, by its name or display name (e.g. Spooler)."
    parameters = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}

    def run(self, args: dict[str, Any]) -> ToolResult:
        found = find_services(str(args["name"]))
        if not found:
            return ToolResult(True, f"No service is called {args['name']!r}.")
        lines = [f"{s['Name']} ({s['DisplayName']}): {s['Status']}, start {s['StartType']}" for s in found]
        return ToolResult(True, "\n".join(lines), data={"services": found})


class SetService(AdminTool):
    name = "set_service"
    description = "Start, stop or restart a Windows service by name or display name. Admin action."
    parameters = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "action": {"type": "string", "enum": ["start", "stop", "restart"]}},
        "required": ["name", "action"],
    }

    def describe_call(self, args: dict[str, Any]) -> str:
        return f"{args.get('action')} the Windows service {args.get('name')}"

    def _resolve(self, name: str) -> dict[str, str]:
        found = find_services(name)
        if not found:
            raise ToolError(f"no service is called {name!r} (try service_status)")
        if len(found) > 1:
            raise ToolError("several services match: " + ", ".join(s["Name"] for s in found))
        service = found[0]
        if not SERVICE_NAME.match(service["Name"]):
            raise ToolError(f"Jarvis does not manage the service {service['Name']!r}")
        return service

    def run(self, args: dict[str, Any]) -> ToolResult:
        service = self._resolve(str(args["name"]))
        name, action = service["Name"], args["action"]
        if action in ("stop", "restart") and name.lower() in PROTECTED_SERVICES:
            raise ToolError(f"{service['DisplayName']} protects or runs Windows itself; Jarvis will not stop it")
        if action == "start" and service["Status"] == "Running":
            return ToolResult(True, f"{service['DisplayName']} is already running.")
        if action == "stop" and service["Status"] == "Stopped":
            return ToolResult(True, f"{service['DisplayName']} is already stopped.")
        if action == "restart":
            command = ["/c", f"net stop {name} /y && net start {name}"]
        else:
            command = ["/c", f"net {action} {name}" + (" /y" if action == "stop" else "")]
        code = run_elevated("cmd.exe", command)
        if code != 0:
            raise ToolError(f"could not {action} {service['DisplayName']} (net exit code {code})")
        undo = None
        if action != "restart":
            undo = {"name": name, "action": "stop" if action == "start" else "start"}
        verb = {"start": "Started", "stop": "Stopped", "restart": "Restarted"}[action]
        return ToolResult(True, f"{verb} {service['DisplayName']}.", data={"name": name}, undo=undo)

    def verify(self, args: dict[str, Any], result: ToolResult) -> str | None:
        name = result.data.get("name")
        if not name:
            return None
        want = "Stopped" if args["action"] == "stop" else "Running"
        found = find_services(name)
        if found and found[0]["Status"] != want:
            return f"{name} is {found[0]['Status']}, not {want}"
        return None

    def undo(self, undo: dict[str, Any]) -> ToolResult:
        try:
            return self.run({"name": undo["name"], "action": undo["action"]})
        except ToolError as exc:
            return ToolResult(False, str(exc))


# ---- firewall ---------------------------------------------------------------------------------------------------


def firewall_states() -> dict[str, str]:
    proc = _run(["netsh", "advfirewall", "show", "allprofiles", "state"])
    states, current = {}, None
    for line in proc.stdout.splitlines():
        m = re.match(r"\s*(Domain|Private|Public) Profile", line)
        if m:
            current = m.group(1).lower()
        m = re.match(r"\s*State\s+(ON|OFF)", line)
        if m and current:
            states[current] = m.group(1).lower()
    return states


class FirewallStatus(Tool):
    name = "firewall_status"
    description = "Show whether Windows Firewall is on or off for the domain, private and public networks."

    def run(self, args: dict[str, Any]) -> ToolResult:
        states = firewall_states()
        if not states:
            raise ToolError("could not read the firewall state")
        return ToolResult(True, "Firewall: " + ", ".join(f"{p} {s}" for p, s in states.items()), data=states)


class SetFirewall(AdminTool):
    name = "set_firewall"
    description = "Turn Windows Firewall on or off, for all networks or one profile. Admin action."
    parameters = {
        "type": "object",
        "properties": {
            "state": {"type": "string", "enum": ["on", "off"]},
            "profile": {"type": "string", "enum": list(PROFILES)},
        },
        "required": ["state"],
    }

    def describe_call(self, args: dict[str, Any]) -> str:
        where = "all networks" if args.get("profile", "all") == "all" else f"{args['profile']} networks"
        warn = " (this leaves the computer less protected)" if args.get("state") == "off" else ""
        return f"turn the Windows Firewall {args.get('state')} for {where}{warn}"

    def run(self, args: dict[str, Any]) -> ToolResult:
        profile = args.get("profile", "all")
        before = firewall_states()
        code = run_elevated("netsh.exe", ["advfirewall", "set", PROFILES[profile], "state", args["state"]], timeout=120)
        if code != 0:
            raise ToolError(f"netsh could not change the firewall (exit code {code})")
        changed = [p for p in (PROFILES if profile == "all" else [profile]) if p != "all"]
        undo = {"previous": {p: before[p] for p in changed if p in before and before[p] != args["state"]}}
        return ToolResult(True, f"Firewall turned {args['state']} for {profile} networks.",
                          undo=undo if undo["previous"] else None)  # fmt: skip

    def verify(self, args: dict[str, Any], result: ToolResult) -> str | None:
        states = firewall_states()
        profile = args.get("profile", "all")
        wrong = [p for p, s in states.items() if (profile in ("all", p)) and s != args["state"]]
        return f"the firewall is still {states[wrong[0]]} for {', '.join(wrong)}" if wrong else None

    def undo(self, undo: dict[str, Any]) -> ToolResult:
        try:
            for profile, state in undo["previous"].items():
                run_elevated("netsh.exe", ["advfirewall", "set", PROFILES[profile], "state", state], timeout=120)
        except ToolError as exc:
            return ToolResult(False, str(exc))
        return ToolResult(True, "Firewall put back: " + ", ".join(f"{p} {s}" for p, s in undo["previous"].items()))


def build() -> list[Tool]:
    return [PowerOff(), FindPackage(), InstallApp(), UninstallApp(), ServiceStatus(), SetService(), FirewallStatus(),
            SetFirewall()]  # fmt: skip
