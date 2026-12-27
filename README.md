# Sparky for Home Assistant

A Home Assistant integration for Sparky, a reverse proxy manager for home labs.

**Status:** under development. Nothing to install yet.

## What it will do

- Show Sparky's status and statistics as sensors: services, certificates, traffic and bans.
- Turn Sparky's notices into Home Assistant events that automations can start on.
- Let an automation ban a public address for a while, within the limits that Sparky sets.

The integration talks to Sparky with an API key that only works from inside the home network. A key can read and stop traffic, never let traffic in.

## License

MIT, see [LICENSE](LICENSE).
