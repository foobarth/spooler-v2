---
sidebar_position: 6
---

# Notifications

Spooler tells you when something happens: a print finishes, a printer stops, a spool runs low. You choose where it sends notifications (the channels), and each person chooses what they want to hear about (the events).

Setup is split between **Settings → Notifications** (your own destinations and events), **Settings → Shared destinations** (shared destinations and their shared events, for admins), and **Settings → Plugins** (transports).

## Destinations

Notifications go to named **destinations**. Each destination picks a transport and keeps its own configuration; the same transport can have several destinations.

- **My destinations** (under **Settings → Notifications**) are yours: your browser push devices, plus personal destinations you add for enabled transports when you have the *Set up own notification channels* permission. They receive your own event choices.
- **Shared destinations** (admin, under **Settings → Shared destinations**) are named targets for group chats, integrations and system notifications, with **Destinations** and **Shared events** tabs. They receive those shared event choices.
- **Transports** are switched on/off under **Settings → Plugins**. Browser push is built in and personal-only (its destinations are the registered browser devices); MQTT is built in and shared-only, using the broker from [Settings → MQTT](integrations.md#mqtt-and-home-assistant). ntfy, Telegram, Discord, Mattermost, webhook and third-party transports are bundled/installed plugins that are **disabled until you enable them** under **Settings → Plugins**. An upgrade enables only the plugins that were already configured and in use.

| Transport | How it is provided | What you need |
|---|---|---|
| **Browser push** | Built in | Nothing. Notifications reach this device, also when the app is closed. On a phone, open Spooler over HTTPS (see [Getting started](getting-started.md#use-it-on-your-phone)). Push endpoints must be public HTTPS addresses (including UnifiedPush servers); set `PUSH_ALLOWED_HOSTS` to comma-separated hosts (a leading dot allows subdomains) to allow a private or self-hosted push server. |
| **MQTT** | Built in | The [MQTT integration](integrations.md#mqtt-and-home-assistant). Every notification is published as JSON on `spooler/notification`, so automations on your broker can act on it. |
| **ntfy** | Plugin `spooler.notify.ntfy` | A topic on ntfy.sh or your own ntfy server, and an access token if the topic needs one. |
| **Telegram** | Plugin `spooler.notify.telegram` | Your own bot: its token and the chat ID. For a group with topics, also the topic number. |
| **Discord** | Plugin `spooler.notify.discord` | A channel webhook. |
| **Mattermost** | Plugin `spooler.notify.mattermost` | An incoming webhook for the channel (**Integrations → Incoming Webhooks**). Its address contains `/hooks/`. Text only: Mattermost webhooks take no pictures. |
| **Webhook** | Plugin `spooler.notify.webhook` | An address. Every notification is sent there as JSON (`POST`). The [API page](api.md#webhook-payload) describes the payload. |

Tokens and webhook addresses are stored encrypted in Spooler's notification destinations file and never shown again in the interface. Each destination has **Send test**, **Save**, **Rename** and **Delete**.

An address that redirects is refused with an error rather than followed; the error says whether it moved to another path, to https, to another port, or to a different host.

Private and LAN addresses work by default, so ntfy and Home Assistant on your own network keep working. An admin can switch **Allow private and LAN addresses for personal destinations** off under **Settings → Notifications** (the admin section near the plugin list): ordinary users then need a public address, while shared destinations and admins' own destinations may still use private ones. Link-local and cloud metadata addresses are always refused, and existing destinations are checked again when sending (the address is resolved at check time, not pinned to the connection).

**Sharing credentials.** Some transports have reusable credentials (for example the Telegram bot token or the ntfy server/access token). An admin can turn on **Share credentials with personal destinations** on one shared destination per transport. A person can then turn on **Use configured <transport>** on their own destination to borrow those credentials while keeping their own target fields (chat ID, topic, webhook address). Nothing is borrowed implicitly. Turning sharing off or deleting the sharing destination asks first when personal destinations still borrow it; those destinations show as not set up until they have their own credentials.

## Events

Pick the events you want to be told about. Some have a setting of their own, and the ones marked 📷 can include a camera picture (**Include photo**).

Events are grouped into collapsible sections with an on-count, so the page stays short. Start from **Important only** (print complete, paused, nozzle overheat, errors, filament runout, possible print failure, offline and service due) or **Everything**, or press **Choose events** and switch individual events to make a **Custom** mix; photos and per-event settings are kept as they are when you pick a preset. If you have no destinations yet, Settings → Notifications shows a short set-up card first and keeps the event list behind **Preview events**. Settings → Shared destinations keeps **Destinations** and **Shared events** in separate tabs; the **Shared events** tab asks for a shared destination first until one exists.

| Event | When |
|---|---|
| **Print started** 📷 | A print begins. |
| **Print complete** 📷 | A print finishes or is cancelled. |
| **Print paused** 📷 | A print pauses, with the cause. Pauses you start from Spooler aren't announced. |
| **Print error** 📷 | The printer reports an error, with the cause and code when known. This includes a failed levelling or calibration run. |
| **Filament runout** 📷 | The printer stops because the filament ran out. |
| **Layer checkpoint** 📷 | A layer number you choose is reached. |
| **Possible print failure** 📷 | The [spaghetti detector](camera.md#spaghetti-detection) thinks a print is failing. |
| **Printer offline** | A printer has been unreachable for a number of minutes you choose (5 by default), and again when it's back. |
| **Nozzle overheat** | The nozzle goes above a temperature you choose (260 °C by default) while printing. |
| **Nozzle still hot** | The nozzle is above a temperature you choose while the printer is idle. |
| **Nozzle cooled down** | A nozzle that was hot while idle has cooled below a temperature you choose. Useful for switching the printer off. |
| **Bed cooled down** | The bed has cooled below a temperature you choose. Useful for switching off, and for taking the part off safely. |
| **Switched off after cooldown** | Spooler switched a printer's plug off after a print, once the nozzle had cooled (see [power buttons](integrations.md#power-buttons)). |
| **Spool almost empty** | A spool drops below an amount you choose (100 g by default). The same event covers a print that starts with too little filament (see [Spools](spools.md#filament-checks)). |
| **Firmware changed** | A printer reports another firmware version than before, and whether it's tested with Spooler. |
| **Service due** | A reminder in the [service logbook](printers.md#service-logbook) has come due. |
| **New print request** | Someone asks for a print. Only sent to people who handle requests. |

A planned start that's called off is always announced (see [Planned starts](printing.md#planned-starts)).

**No floods.** The same event is sent at most once per printer every 10 minutes. Moments that only happen once are always sent: a print starting, pausing, finishing, being cancelled or failing, a printer fault, a possible print failure and a new request.

## Per person

Everything under **Settings → Notifications** is personal: **My destinations** lists your browser push devices and personal destinations, and **Events** is the single list of what you want to hear about. These choices apply to all of your own destinations above; they only cover printers you may see. Event switches, presets, plugin switches and the admin limits save as soon as you change them; there is no Save button. When login is off there is no signed-in user, so **Settings → Notifications** edits the shared events directly.

- **Browser push** goes only to that person's own devices, and only about printers they may see. Each user can register up to 20 devices, a browser can only unregister its own device, and a shared browser moves its device to the account that turns it on (different subscription keys cannot claim another account's device).
- **Shared destinations** are set up by someone allowed to change settings and send the **Shared events** chosen on the Shared destinations page.
- People with permission to set up their own channels can add their own destinations for any enabled personal transport, including several on the same transport; it is stored encrypted in Spooler's notification destinations file. A destination whose transport is disabled or uninstalled stays visible as unavailable until the transport returns; deleting a person removes their destinations and secrets.

## Plugins

Plugins can send their own notifications through the channels above, using templates they declare. An admin turns a plugin's notifications on under **Settings → Notifications → Plugins**; consent is off by default. When a plugin is enabled for the first time, its templates are switched on as shared events; an admin can switch each template off again under **Settings → Shared destinations → Shared events → Plugin events**, or change the maximum number of plugin notifications per hour (60 by default).

Each template is an ordinary event: people can choose it for their own devices and channels like the events above, under **Plugins** on **Settings → Notifications**; shared plugin events have switches under **Shared events** on the Shared destinations page. If an admin lowers the per-hour ceiling below a plugin's own limit, that plugin's notifications are muted until the ceiling is raised again.

## Telegram commands *(off)* {#telegram-commands}

Ask the Telegram bot about your printers. Enable the **Telegram** transport plugin under **Settings → Plugins**, switch on **Telegram commands** in its settings there, and choose the shared Telegram destination for commands in the **Transports** list on the same page. It uses that destination's bot token, chat and topic; if you have several shared Telegram destinations, commands stop until one is chosen, and deleting the chosen destination clears the choice.

| Command | Answer |
|---|---|
| `/status` | Every printer's state, file, progress, layer, time left and temperatures, with a camera picture. |
| `/status CC1` | One printer, by its name or the start of it. |
| `/picture CC1` | A fresh camera picture. If the light is off, it's switched on for the picture and off again afterwards. |
| `/help` | The commands. They also show up in Telegram's command menu. |

Spooler fetches the messages from Telegram itself, so no port has to be opened. It answers only that chat (and topic, if one is set), and skips commands sent while Spooler was off.

The commands only read. Nothing can control a printer from Telegram.

:::caution[One reader per bot]
Only one program can read a bot's messages. Don't use a bot that something else already reads from.
:::
