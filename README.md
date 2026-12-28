# Sparky for Home Assistant

A Home Assistant integration for Sparky, a reverse proxy manager for home labs. It shows Sparky's status and statistics as sensors, turns Sparky's notices into events that automations can start on, and lets an automation ban a public address for a while.

> **Not usable yet.** The integration talks to Sparky's API under `/api/v1`, and that API is not in a released version of Sparky yet. Until it is, there is no release of this integration, and setting it up fails. The first release, 0.1.0, comes when Sparky's API is released and the integration has been tried against it.

![A dashboard with Sparky's requests, stopped requests, bans per hour, status, response time and top countries](docs/images/dashboard.png)

*The picture is drawn with made-up figures, to show the dashboard below. It is not a screenshot.*

## What it does

- **Sensors** for Sparky's last hour: requests, stopped requests, server errors, signed-in requests and the response time, plus active bans, certificates, hosts with problems, unread notices, the last backup, free disk space and the countries of the last day.
- **Binary sensors** for the protection, the traffic from the internet, each of Sparky's components and the stream of notices.
- **An event entity**, Notices, that gets one event per notice from Sparky, with the notice's level as the event type.
- **A service**, `sparky.ban_address`, that bans one IPv4 address in Sparky for 1 to 168 hours.
- **Repairs** when Sparky switches the key off, does not accept Home Assistant's address, is in safe mode, or presents a new certificate.

Sparky is polled every 30 seconds for the summary and every 5 minutes for the hosts, the countries and the key. Notices arrive at once over a stream that Home Assistant keeps open to Sparky.

## Installation

The integration is installed from Home Assistant's Marketplace as a custom repository. It needs Home Assistant 2026.11 or later.

1. In Home Assistant, open **Settings › Marketplace**.
2. Open the menu, choose **Custom repositories**, and add `https://github.com/mattahr/sparky_integration` with the type **Integration**.
3. Find **Sparky** in the Marketplace, install it and restart Home Assistant.

Without the Marketplace, copy `custom_components/sparky` from this repository into the `custom_components` folder of your Home Assistant configuration, and restart.

## Create the key in Sparky

Open **Settings › API keys** in Sparky and create a key for Home Assistant.

- **Level:** **Read** is enough for the sensors, the event and the repairs. Choose **Read and stop** if automations should be able to ban addresses with `sparky.ban_address`.
- **Addresses:** give Home Assistant a fixed address, for example a reservation in the router, and bind the key to it, for example `192.168.1.20`. With an empty list, Sparky binds the key to the first address that uses it.
- **Wrong address:** by default Sparky switches the key off when it is used from another address. If Home Assistant gets a new address, switch the key on again in Sparky. **Refuse** keeps the key working from the right address instead.

Sparky shows the key once. It also shows the address to use and the fingerprint of its own certificate. Keep the page open while you set up the integration.

A key works only from inside the home network, on Sparky's own port, and only while the admin who created it is still an admin.

## Setup

In Home Assistant, open **Settings › Devices & services › Add integration** and choose **Sparky**. Enter the address that Sparky showed and the key.

- **With a name**, for example `https://sparky.example.org:18444`, Home Assistant checks Sparky's certificate like any other HTTPS site. Sparky has an ACME certificate for its name.
- **With an IPv4 address**, for example `https://192.168.1.10:18444`, there is no certificate that Home Assistant can check. It shows the fingerprint of the certificate it sees instead. Compare it with the fingerprint in Sparky, and confirm only if they are the same. The key is sent only after you confirm, and Home Assistant then accepts no other certificate. When Sparky renews its own certificate, a repair shows the new fingerprint for you to compare again.

The address must use HTTPS. The same Sparky cannot be added twice: it is known by its id, so a new address or a restore of Sparky on a new server keeps the same device. To change the address later, use **Reconfigure** on the integration. It accepts only the same Sparky.

## Entities

All entities belong to one device, named after Sparky. In the examples below the device is named Sparky.

| Entity | Type | What it shows |
|---|---|---|
| Protection | binary sensor, problem | On when Sparky's protection is not working. |
| Traffic from the internet | binary sensor | On when Sparky lets traffic in from the internet. |
| Panel, Internal edge, External edge, CrowdSec, AppSec, Authelia | binary sensor, running | Whether each part of Sparky is running. |
| Stream | binary sensor, connectivity, diagnostic | Whether the stream of notices is open. |
| Requests last hour | sensor | Requests through Sparky in the last hour. |
| Stopped last hour | sensor | Requests that Sparky stopped in the last hour. |
| Server errors last hour | sensor | Answers with a server error in the last hour. |
| Signed-in requests last hour | sensor | Requests from signed-in users in the last hour. |
| Response time p95 | sensor, duration in ms | The 95th percentile of the response time in the last hour. |
| Active bans | sensor | Active bans, with the attribute `by_origin`. |
| Certificates expiring soon, Certificates not renewing | sensor | Certificates that need attention. |
| Next certificate expiry | sensor, timestamp | When the next certificate expires. |
| Hosts with problems | sensor | Hosts that do not answer or answer with errors. |
| Unread notices, Unread critical notices | sensor | Notices nobody has read in Sparky. |
| Last backup | sensor, timestamp | The last backup that went well. |
| Free disk space | sensor, data size, diagnostic | Free space on Sparky's disk. |
| Countries last day | sensor | Countries with traffic in the last day, with the attribute `top`: the 10 largest and their requests. |
| Notices | event | One event per notice, see below. |
| *Host* requests, *Host* response time p95, *Host* problem | sensor, sensor and binary sensor | The same per host. They are disabled from the start; enable the ones you want. |

### The Notices event

Each notice from Sparky fires an event on the entity Notices. The event type is the notice's level, `info`, `warning` or `critical`. The event has these attributes:

| Attribute | Meaning |
|---|---|
| `id` | The notice's id in Sparky. |
| `kind` | What happened, for example `anomaly`, `guess_banned`, `service_down` or `cert_not_renewed`. |
| `subject` | What it concerns, for example a certificate's name or an address. |
| `address` | The IPv4 address the notice concerns, or empty. |
| `message` | One sentence, in the language chosen in Sparky. |
| `at` | When it happened, in UTC. |
| `test` | `true` for a test notice. |
| `replayed` | `true` for a notice that Home Assistant fetched afterwards and that is older than 2 minutes. |

When the stream has been down, for example while Home Assistant or Sparky restarted, the integration fetches the notices it missed, and each comes once. The first time the integration connects, it starts at the latest notice and fetches nothing older. A notice that is fetched afterwards and is more than 2 minutes old has `replayed` set, so that an automation can skip it. `replayed` compares the notice's time from Sparky with Home Assistant's clock, so both machines should keep their clocks right with NTP.

Start an automation on the entity with Home Assistant's trigger for event entities, and filter on the level with the event type and on the kind with the attribute:

```yaml
triggers:
  - trigger: event.received
    target:
      entity_id: event.sparky_notices
    options:
      event_type:
        - critical
conditions:
  - condition: template
    value_template: "{{ not trigger.to_state.attributes.replayed }}"
actions:
  - action: notify.notify
    data:
      title: Sparky
      message: "{{ trigger.to_state.attributes.message }}"
```

### The service `sparky.ban_address`

The service bans one IPv4 address in Sparky. The key needs the level **Read and stop**. Only an admin in Home Assistant, or an automation, may call it.

| Field | Required | Meaning |
|---|---|---|
| `config_entry_id` | yes | The Sparky that bans the address. |
| `address` | yes | One IPv4 address. Networks, names and IPv6 are refused. |
| `hours` | no | 1 to 168 hours, 4 by default. |
| `reason` | no | Shown with the ban in Sparky, at most 200 characters on one line. |

```yaml
action: sparky.ban_address
data:
  config_entry_id: "{{ config_entry_id('event.sparky_notices') }}"
  address: 203.0.113.5
  hours: 4
  reason: Home Assistant
response_variable: ban
```

The answer is the address, when the ban ends, and whether the address was already banned. A ban that is already there is not extended.

```yaml
address: 203.0.113.5
until: "2026-12-27T14:30:00Z"
already_banned: false
```

Sparky refuses to ban private and reserved addresses, networks marked Never ban, its own addresses and networks, your own networks, addresses that someone is signed in to Sparky from, addresses an admin has signed in from in the last seven days, and addresses it has seen through Cloudflare in the last day. Each refusal has its own message. All keys together can ban at most 20 addresses an hour, and the service says so when the cap is reached. A ban shows in Sparky under **Protection › Bans** as a manual ban, and can be lifted there.

**Your home's external address can be banned.** Sparky exempts it only from its traps, not from a key. Someone on your guest network, or a device at home that reaches a host by its public name, can then get the whole home banned from your public hosts, unless someone there is signed in to Sparky or an admin has signed in lately. To prevent it, add the address as a network of its own, for example `203.0.113.5/32`, with **Never ban** under **Hosts › Networks** in Sparky. Sparky then counts everyone who shares the address as one of your own networks, so check which sign-in your hosts require from it. Change the network when your external address changes.

## A dashboard to paste

Open a dashboard, choose **Edit › Raw configuration editor**, and paste this as a view. Change `sparky` in the entity ids if your device has another name.

```yaml
title: Sparky
path: sparky
cards:
  - type: history-graph
    title: Traffic
    hours_to_show: 24
    entities:
      - entity: sensor.sparky_requests_last_hour
        name: Requests
      - entity: sensor.sparky_stopped_last_hour
        name: Stopped
      - entity: sensor.sparky_server_errors_last_hour
        name: Server errors
  - type: statistics-graph
    title: Per hour
    chart_type: bar
    period: hour
    days_to_show: 2
    stat_types:
      - mean
    entities:
      - entity: sensor.sparky_requests_last_hour
        name: Requests
      - entity: sensor.sparky_active_bans
        name: Active bans
  - type: entities
    title: Status
    entities:
      - entity: binary_sensor.sparky_protection
      - entity: binary_sensor.sparky_traffic_from_the_internet
      - entity: binary_sensor.sparky_panel
      - entity: binary_sensor.sparky_internal_edge
      - entity: binary_sensor.sparky_external_edge
      - entity: binary_sensor.sparky_crowdsec
      - entity: binary_sensor.sparky_appsec
      - entity: binary_sensor.sparky_authelia
      - entity: sensor.sparky_hosts_with_problems
      - entity: sensor.sparky_unread_notices
      - entity: sensor.sparky_next_certificate_expiry
      - entity: sensor.sparky_last_backup
  - type: gauge
    name: Response time p95
    entity: sensor.sparky_response_time_p95
    min: 0
    max: 1000
    severity:
      green: 0
      yellow: 300
      red: 700
  - type: markdown
    title: Countries, last day
    content: |
      | Country | Requests |
      |:--|--:|
      {% for row in state_attr('sensor.sparky_countries_last_day', 'top') or [] -%}
      | {{ row.code }} | {{ row.requests }} |
      {% endfor %}
```

## Blueprints

Two blueprints for automations are in [`blueprints/automation/sparky`](blueprints/automation/sparky). The Marketplace does not install blueprints, so import them with the buttons, or with **Settings › Automations & scenes › Blueprints › Import blueprint** and the file's address on GitHub.

- **Ban the address in a notice** ([`ban_on_notice.yaml`](blueprints/automation/sparky/ban_on_notice.yaml)) bans the address in a notice. You choose the lowest level (`warning` by default), the kinds (empty means every kind), the hours (4 by default) and the reason. It skips notices without an address, test notices and notices that were fetched afterwards.

  [![Import the blueprint Ban the address in a notice](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fmattahr%2Fsparky_integration%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fsparky%2Fban_on_notice.yaml)

- **Ask on the phone before banning** ([`ask_on_phone.yaml`](blueprints/automation/sparky/ask_on_phone.yaml)) sends the notice to your phone with the button **Ban for 4 hours**, bans when you press it, and tells the phone whether the ban went through. It needs the Home Assistant app on the phone and its notify action, for example `notify.mobile_app_my_phone`.

  [![Import the blueprint Ask on the phone before banning](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2Fmattahr%2Fsparky_integration%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fsparky%2Fask_on_phone.yaml)

## Security

- **What the key can do:** read Sparky's summary, hosts, countries and notices, keep the stream of notices open, and, with the level Read and stop, ban one public IPv4 address at a time for at most a week. Sparky's own guards decide which addresses can be banned, and keys share a cap of 20 bans an hour.
- **What the key cannot do:** let traffic in, change hosts or settings, lift bans, manage keys, or reach Sparky from outside the home network. It works only from the addresses it is bound to, and only while its creator is an admin. In safe mode no key works.
- **Why a stream instead of Sparky's webhook:** with the stream, Home Assistant connects out to Sparky with the key, over HTTPS that it checks. Home Assistant needs no open port and no secret webhook address that anyone who learns it could post to, and Sparky does not need to reach Home Assistant at all. Notices missed while the stream was down are fetched afterwards, which a webhook cannot do.
- **The key in Home Assistant** is kept in the config entry. It never appears in logs, errors or diagnostics; the diagnostics also leave out the fingerprint and Sparky's address. With an IPv4 address, the key is sent only to the certificate you confirmed.
- **Automations that ban:** the blueprints skip notices that were fetched afterwards and test notices, so a restart does not ban old addresses. Sparky refuses addresses that come through Cloudflare, because there others can make up the address.

## Development

The tests run against a fake Sparky that answers with the examples in Sparky's API contract.

```sh
python3.14 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/pytest -q
.venv/bin/ruff check .
```

## License

MIT, see [LICENSE](LICENSE).
