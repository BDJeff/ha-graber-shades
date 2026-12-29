# Schedule verification and notifications

Use the run_schedule action with a routine name and rail targets. Recovery derives its work from the actual submitted targets and the current entity registry. No additional scripts or helpers are required.

The controller owns motion, delivery safety and any permitted corrections. After the movement and settling window, the schedule tracker records unresolved targets in Home Assistant storage for this integration entry. It compares settled active measurements with the request time and the normal endpoint tolerance. A changed passive display value cannot clear a failure. Each confirmed rail drops out of the alert independently. A newer command supersedes outstanding verification for that motor. Dismissing the schedule notification stops its follow-up checks. This does not cancel a motor command.

The tracker requests one position read per unresolved motor per retry interval, using the integration's configured base polling interval. It skips moving shades and shares normal controller locking. After a restart it restores unresolved checks, never movement commands. The tracker is separate from the receiver health manager.

## Optional phone notifications

Home Assistant's persistent notifications work without a phone. Automations can listen to these events and select their own notification destination.

| Event | Suggested action |
| --- | --- |
| graber_shade_command_failed | Show the supplied title and message |
| graber_schedule_alert_updated | Replace the previous message with the remaining targets |
| graber_schedule_alert_cleared | Clear the notification if present |

Use trigger.event.data.notification_id as a stable notification tag. The payload also provides title and message. A clear can indicate confirmation, supersession or manual dismissal. It does not establish that all earlier commands physically moved a shade.

No mobile device, provider, dashboard path or home-specific script is required by the tracker.
