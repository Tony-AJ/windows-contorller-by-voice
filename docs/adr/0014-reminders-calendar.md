# ADR-0014: Local reminders and the calendar link

Status: accepted (2026-12-19)

## Context

Meeting reminders were the last Phase 6 item not built. The laptop has the new Outlook, which cannot be scripted, and no
Office. The user wants reminders that work with no internet, plus their Outlook calendar.

## Decision

- **Local reminders** (`add_reminder`, `list_reminders`, `cancel_reminder`): kept in `.jarvis/reminders.json`.
  - Times are parsed in code from how people say them ("tomorrow at 3pm", "in 20 minutes", "friday 9:30",
    "24 dec 6pm"), so the model passes the user's words instead of working out dates.
  - Each reminder is a one-time Task Scheduler task `Jarvis\reminder-<id>`, registered through PowerShell's
    ScheduledTasks module. That avoids `schtasks /SD`, whose date format depends on the region. No admin rights are
    needed. With StartWhenAvailable, a reminder missed while the laptop slept fires when it wakes.
  - At the time, `jarvisw --remind <id>` speaks the reminder and shows a notification, marks it done and deletes its
    task. This works offline and while Jarvis is closed.
  - Only the id is on the task's command line. Values reach PowerShell through environment variables, so a reminder's
    text cannot inject anything.
- **Calendar link** (`CALENDAR_URL`): the new Outlook can publish a calendar as a private iCal link (Settings > Calendar
  > Shared calendars > Publish a calendar); Google Calendar has one too.
  - `calendar_events` answers "what's on today / tomorrow / this week". Repeating meetings are expanded
    (`recurring-ical-events`), times are converted to local time, and cancelled ones are skipped.
  - The link is fetched at most every 10 minutes. The last good copy is kept in `.jarvis/calendar.ics`, so the
    calendar works offline and the answer says when it comes from the saved copy.
  - `NOTICES=meetings` speaks a heads-up `MEETING_WARN` minutes before each timed meeting, once per meeting, while
    Jarvis runs (it starts at sign-in if enabled).
- **The link is a secret**: anyone holding it can read the calendar. It is write-only in the settings window, never
  printed, and kept out of error messages (download errors give the error type, not the URL). `.ics` links are hidden
  from every tool observation, like API keys.
- **Event titles are untrusted**: anyone can send an invitation, so titles reach the model as observations like any
  other tool output.
- Libraries: `icalendar` and `recurring-ical-events` (about 7 MB) in the `calendar` extra, installed by default.

## Consequences

- Checked for real: a reminder set 2 minutes ahead was spoken and shown, marked done, and its task deleted itself.
- Live eval on local gemma4:e2b: "remind me to call the bank tomorrow at 3pm" and "remind me in 20 minutes to check the
  oven" both made the right `add_reminder` call.
- Meeting heads-ups need Jarvis running; reminders do not. Copying upcoming meetings into one-time tasks would close
  that gap, and is left for later.
- The calendar link is read-only: Jarvis cannot add meetings to Outlook. Adding them would need Microsoft Graph and a
  sign-in, which is out of scope for now.
