---
sidebar_position: 6
---

# Notifications

Spooler tells you when something happens: a print finishes, a printer stops, a spool runs low. You choose where it sends notifications (the channels), and each person chooses what they want to hear about (the events).

Everything is under **Settings → Notifications**.

## Channels

Notifications go to **browser push**, **MQTT** and to the enabled notification channel plugins. Browser push and MQTT are built in; ntfy, Telegram, Discord, Mattermost, webhook and third-party channels are bundled/installed plugins that are **disabled until you enable them** under **Settings → Plugins**. An upgrade enables only the channel plugins that were already configured and in use.

Under **Settings → Notifications → Shared channels** fill in the enabled channels' details. Each has a **Send test** button.

| Channel | How it is provided | What you need |
|---|---|---|
| **Browser push** | Built in | Nothing. Notifications reach this device, also when the app is closed. On a phone, open Spooler over HTTPS (see [Getting started](getting-started.md#use-it-on-your-phone)). |
| **MQTT** | Built in | The [MQTT integration](integrations.md#mqtt-and-home-assistant). Every notification is published as JSON on `spooler/notification`, so automations on your broker can act on it. |
| **ntfy** | Plugin `spooler.notify.ntfy` | A topic on ntfy.sh or your own ntfy server, and an access token if the topic needs one. |
| **Telegram** | Plugin `spooler.notify.telegram` | Your own bot: its token and the chat ID. For a group with topics, also the topic number. |
| **Discord** | Plugin `spooler.notify.discord` | A channel webhook. |
| **Mattermost** | Plugin `spooler.notify.mattermost` | An incoming webhook for the channel (**Integrations → Incoming Webhooks**). Its address contains `/hooks/`. Text only: Mattermost webhooks take no pictures. |
| **Webhook** | Plugin `spooler.notify.webhook` | An address. Every notification is sent there as JSON (`POST`). The [API page](api.md#webhook-payload) describes the payload. |

Tokens and webhook addresses are stored encrypted in Spooler's notification destinations file and never shown again in the interface. Channel plugins (ntfy, Telegram, Discord, Mattermost, webhook) are switched on/off under **Settings → Plugins**. Browser push and MQTT notifications remain core channels: their switches stay on the Shared channels cards under **Settings → Notifications**, and **Settings → Notifications** keeps the master **Notifications** switch. The old feature switches for ntfy, Telegram, Discord and webhook are retired and migrated into plugin enablement; the MQTT notification switch is not retired.

## Events

Pick the events you want to be told about. Some have a setting of their own, and the ones marked 📷 can include a camera picture (**Include photo**).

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

With several users, each person chooses their own events under **Settings → Notifications**.

- **Browser push** goes only to that person's own devices, and only about printers they may see.
- The **shared channels** are set up by someone allowed to change settings. They send the events chosen there.
- People with the permission to set up their own channels also get **My destinations**: their own destinations for each enabled channel plugin. A field marked as falling back to the shared setting (for example the Telegram bot token) only needs a personal value to override the shared one.

Under **Settings → Notifications**, **My destinations** (or **Devices** for people without own channels) lists the browser devices that get push notifications for you, each with **Remove**.

## Plugins

Plugins can send their own notifications through the channels above, using templates they declare. An admin turns a plugin's notifications on under **Settings → Notifications → Plugins**; consent is off by default. When a plugin is enabled for the first time, its templates are switched on as events, and the admin can switch each template off again or change the maximum number of plugin notifications per hour (60 by default).

Each template is an ordinary event: people can choose it for their own devices and channels like the events above, under **Plugins** in the same section. If an admin lowers the per-hour ceiling below a plugin's own limit, that plugin's notifications are muted until the ceiling is raised again.

## Telegram commands *(off)* {#telegram-commands}

Ask the Telegram bot about your printers. Enable the **Telegram** channel plugin under **Settings → Plugins** and switch on **Telegram commands** in its settings there. It uses the bot token, chat and topic from the Telegram channel above.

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
