---
sidebar_position: 9
---

# Integrations

Connect Spooler to the rest of your home: an MQTT broker and Home Assistant, your own buttons and smart plugs, and Spoolman.

## MQTT and Home Assistant {#mqtt-and-home-assistant}

Spooler can publish what your printers are doing to your own MQTT broker. Home Assistant then finds them by itself.

Under **Settings → MQTT**, switch the integration on and fill in:

- **MQTT broker address**: `mqtt://<broker>:1883`, or `mqtts://<broker>:8883` for TLS;
- **MQTT username** and **MQTT password**, if your broker needs them;
- **Publish Home Assistant discovery entities**: on by default;
- under **Show advanced**: the **TLS CA bundle file**, for `mqtts://` with your own certificate authority, and the **camera snapshot cadence while printing** (how often a picture is published, in seconds, 10 by default).

Switching the integration off collapses its setup; saved values stay under **Review**.

What Spooler publishes:

| Topic | What |
|---|---|
| `spooler/<printer id>/state` | The printer's status, progress, layer, temperatures and filament, as JSON. |
| `spooler/<printer id>/camera/frame` | A camera picture while printing. |
| `spooler/notification` | Every [notification](notifications.md) as JSON, when the MQTT notification channel is on. |
| `spooler/bridge/availability` | Whether Spooler is connected. |
| `homeassistant/…/config` | The discovery entries Home Assistant reads. |

Spooler only reads from the printers for this; nothing on MQTT can control a printer. When you switch the integration off (**Settings → MQTT**) or change the broker, Spooler removes what it published, so the entities disappear from Home Assistant instead of going stale.

To show Spooler itself in a Home Assistant dashboard card or another start page, Spooler refuses framing by default; set `FRAME_ANCESTORS` to the comma-separated origins allowed to frame it (for example `FRAME_ANCESTORS=http://homeassistant.local:8123`).

For a camera in Home Assistant with a live picture, see [Camera](camera.md#a-camera-for-home-assistant).

## Webhook buttons {#webhook-buttons}

Your own buttons that send an HTTP request: a scene in Home Assistant, a fan, a light, anything with a web address. Make them under **Settings → Buttons** → **Add button**:

- **Label**: the text on the button.
- **Address** and **Method**, with an optional **JSON body** for POST.
- **API token**: sent as an `Authorization: Bearer` header, for an API that needs one.
- **Placement**: a **Button in the card row** of each printer, a **Power button** (an icon next to Stop), or **Global** in the side menu.
- **Run only while the printer is idle**.
- **Ask before sending**: a confirmation when the button is pressed.

**Test** sends the request once, so you can see that it works. Who may press the buttons is a permission of its own (**Run webhook buttons on printers**).

## Power buttons {#power-buttons}

A power button can switch a **Home Assistant** switch or a **Shelly** plug directly:

1. In the button's **Address**, enter the Home Assistant or Shelly address (for example `http://192.0.2.10:8123`).
2. Press **Detect vendor**. Spooler recognises Home Assistant, a Shelly Gen1 or a Shelly Gen2, and fills in the form.
3. For Home Assistant, paste a long-lived access token (in Home Assistant: **Profile → Security → Long-lived access tokens**). For a Shelly, a username and password only if it asks for a login.
4. Press **Load switches**, and pick the one that powers this printer.

**Switch off after the print** turns the plug off by itself once a print is over and the nozzle has cooled below the **Nozzle cooled down** temperature from [Notifications](notifications.md). Then it waits the **Wait after cooling** minutes (5 by default). It waits for the nozzle, not the bed: switching off stops the hotend fan, and a hot nozzle can clog. If switching off fails, Spooler tries twice more, a minute apart. Choose **Switched off after cooldown** under Notifications to hear when it happened.

Under **Switch off**, choose **Always** (the behaviour above) or **Only during quiet hours**. In quiet-hours mode Spooler arms auto-off only when a print ends inside the quiet-hours window (set under **Settings → Slicer & print requests → Quiet hours**); if the window ends before the switch-off is due, the pending switch-off is cancelled and the printer stays on instead of waiting for the next night.

On the printer card the power button knows the switch state: pressing it turns the plug on or off explicitly (never a blind toggle). Before switching off while the nozzle is still hot (or its temperature is unknown or stale), Spooler explains the heat-creep risk and asks you to **Wait for cooling** or confirm **Power off anyway**. **Ask before sending** still applies to cold power actions, together with the hot warning rather than as a second prompt. While a print is running the button never cuts power: with auto-off enabled it opens a menu to **Skip auto-off after this print** or, for users who can change settings, **Turn off auto-off in general**. After a skip the button and its menu say **Auto-off skipped for this print**, on every device, and **Undo skip** takes it back until the print ends. Clicking a pulsating button while auto-off is pending still cancels the switch-off, and also offers the general setting. If the switch state is unknown, the card asks for an explicit **Turn on** or **Turn off**.

## Spoolman connection {#spoolman-connection}

The Docker install connects Spooler and Spoolman for you. To use another Spoolman, or one behind a reverse proxy, go to **Settings → Spoolman**:

- the **Spoolman URL** Spooler talks to;
- whether Spooler **proxies** the Spoolman interface through itself. On by default, so one port covers everything. Off, the browser goes to Spoolman directly, which helps with your own reverse proxy. The proxied Spoolman page runs on Spooler's own address and origin, so treat Spoolman as trusted as Spooler itself (a compromised Spoolman can act with a signed-in Spooler session);
- under **Show advanced**: a **basic-auth** username and password for a Spoolman behind a proxy that asks for one, and the **address the browser should use** when the Spoolman URL is only reachable from Spooler (a container-internal name, for example). The Spoolman button then opens that address.

**Test connection** checks it at once. The same settings can come from `.env` (`SPOOLMAN_URL`, `PROXY_SPOOLMAN`, `SPOOLMAN_EXTERNAL_URL`). They're the default until something is changed in the interface.

:::note[Hosting Spooler for others]
Set `SPOOLER_LOCK_CONFIG=1` in `.env` to make the environment win every time. The fields on the integration pages are then read-only.
:::

Spooler keeps these values, including the Spoolman password, unencrypted in its data folder (`integrations.json`). Make sure nobody you don't trust can read that folder. Put the basic-auth credentials in the username and password fields, not in the Spoolman URL: URLs with an embedded username or password are refused. Configured secrets of 6 characters or more (Spoolman password, MQTT password, Obico token) are redacted from logs and diagnostics; a shorter password is not added to the redaction list, since it would hide ordinary text, so it can appear in a log.

## The external API

Your own programs can read the print history, pictures and statistics, and set reference numbers, with an API key. The [API page](api.md) describes every address.
