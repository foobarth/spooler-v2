---
sidebar_position: 7
---

# Users and roles

Give each person their own login, decide what they may do and which printers they see, and give programs their own keys.

## Users

**Settings → Users and roles** is for users allowed to manage users. **Add user** asks for a username, a password and a role. You can also limit which printers the user sees. A user who can't see a printer can't print to it or control it either.

Spooler holds up to 50 users. There is always at least one Admin.

## Roles

A role is a set of permissions and a set of printers. Spooler comes with four:

| Role | Can |
|---|---|
| **Admin** | Everything, including permissions added in later versions. Can't be changed or removed. |
| **Operator** | Look, upload and queue files, start prints, control the printer (pause, resume, stop, light, speed), cancel their own jobs, and edit a finished print's details. |
| **Viewer** | Look only. |
| **Family** | Look, and ask for prints (with [print requests](printing.md#print-requests) on). |

Change Operator, Viewer and Family to fit, or make your own roles by ticking permissions:

| Permission | Lets a user |
|---|---|
| See dashboard, printers, cameras, status and history | look |
| Change a finished print's reference, project, note and OK/failed | edit history |
| Upload files and add prints to the queue | queue work |
| Start and confirm prints | start prints, also from the queue |
| Ask for prints | send and follow their own print requests |
| See everyone's print requests, approve or decline them | handle requests |
| Cancel or remove own jobs / anyone's jobs | tidy the queue |
| Change the order of the print queue | plan the work |
| Control the printer | pause, resume, stop, light and speed |
| Run webhook buttons on printers | use the [buttons](integrations.md#webhook-buttons) |
| Advanced control | heaters, fans, axes, homing, levelling and calibration |
| Manage filament / Spoolman ledger | add, edit, remove and link spools, handle the ledger |
| Change settings, features, integrations and notifications | change settings |
| Add, rename and remove printers and change their address | manage printers |
| Set up own notification channels | get **My destinations** (see [Notifications](notifications.md#per-person)) |
| Run service tasks and diagnostics | use the service logbook, forensics and [storage](storage.md) |
| Create and restore backups | handle [backups](backup.md) |
| Manage external API tokens | see, rotate and revoke everyone's [API keys](#api-keys) (everyone sees and rotates their own) |
| Manage users and roles | everything on this page |
| Install, upgrade and remove plugins | manage [plugins](plugins.md) |

A role also has its printers: **every printer** (including ones added later), or a list. A user can have their own list instead of the role's.

## The Me page

Tap your name at the bottom of the side menu to open your **Me** page, your own read-only overview:

- **What you can do**: your role, its permissions and the printers you see.
- **My prints**: the prints you started from Spooler, with records such as your longest print and the most filament in one print, and milestones.
- **My jobs in the queue** and **My recent commands**.
- **Settings**: shortcuts to **Account** (password and signed-in devices), **Appearance** (theme on this device) and, when notifications are on, **Notifications**.

## Settings

Settings is grouped into **Personal** (Account, Appearance, Notifications), **Printers** (Printers, Buttons), **Integrations** (MQTT, Spoolman, Slicer & print requests, Camera & monitoring, Shared destinations), **Access** (Users and roles, API access) and **System** (Plugins, Optional modules, Backup, Storage, Forensics & diagnostics, Server). On a wide screen the groups stay beside the page; on a phone, Settings opens the grouped list and each page has a back arrow.

- **Account** changes your password (asking for your current password first) and shows how many devices are signed in, with **Sign out the others** to end your sessions everywhere else. A sign-in lasts 30 days, but restarting or updating Spooler signs everyone out.
- **Appearance** picks **System**, **Light** or **Dark** for this browser; other devices keep their own choice.
- **Notifications** has your own destinations (browser push devices and personal destinations) and your personal event choices. **Shared destinations** is where an admin sets up shared targets and the events they receive.

## Logging in

Logins are on by default. If a session ends — it expires, Spooler restarts, you sign out elsewhere, your password changes or your account is removed — any open page returns you to sign-in with a short note saying why, and sends you back to the same page after you sign in. After 10 wrong passwords in 5 minutes for one username from one client address, Spooler refuses further login and password-change tries for that username from that address until the 5 minutes are up; other accounts keep working. Behind a reverse proxy, set `TRUSTED_PROXIES` to the proxy's address(es) so Spooler uses the real client address from `X-Forwarded-For` for this limit and marks session cookies `Secure` when that proxy sends `X-Forwarded-Proto: https`; otherwise set `SECURE_COOKIES=true` when TLS ends in front of Spooler. Set `FORCE_HTTPS=true` to redirect plain HTTP requests to HTTPS.

To keep the login outside Spooler's data folder (for Docker secrets, for example), generate a password hash:

```bash
docker compose exec spooler python3 server.py --hash-password
```

and put it in `.env` next to `docker-compose.yml`:

```env
SPOOLER_USERNAME=admin
SPOOLER_PW_HASH=$2b$12$...
```

On first start, that login becomes the first Admin.

### Lost the admin password?

If every admin account loses its password, stop Spooler and reset an admin from the machine that holds its data folder:

```bash
docker compose stop spooler
docker compose run --rm spooler python3 server.py --reset-admin admin
docker compose start spooler
```

Without Docker, run `venv/bin/python server.py --reset-admin admin` from the Spooler folder, as the same user Spooler runs as (for example, not with `sudo` when Spooler runs as a normal user). It asks for the new password twice. If the username is an existing admin, its password is replaced; if it does not exist yet, a new admin account is created. It refuses to run while Spooler is running, and refuses to promote an existing non-admin account. Access to the data folder is the proof of ownership; no network password is involved.

## API keys

Programs don't log in with a password; they use an **API key**. Create keys under **Settings → API access**. An admin with **Change settings** switches on **Allow API access** first, and someone with **Manage external API tokens** creates keys. Everyone sees, rotates and revokes their own keys; an admin with **Manage external API tokens** sees everyone's. Changing a password does not revoke existing keys; revoke them under **Settings → API access**.

Give the key a name (the program that will use it) and a scope:

| Scope | For |
|---|---|
| **Read only** | Reading history, pictures and statistics through the [API](api.md), and the [camera for Home Assistant](camera.md#a-camera-for-home-assistant). |
| **Read + change reference numbers** | The same, plus setting a print's reference number. |
| **Ask for prints** | The [request page](printing.md#who-can-ask) and a web shop. |
| **Upload to the queue** | A [slicer](slicers.md) sending files into the queue. |
| **Send to a printer and start it** | A slicer sending straight to one printer. |

A key sees only the printers of the user who created it. You can also make it for **one printer**; a key for a slicer's Moonraker connection must be. Prints queued or started with the key count for its creator on **Me**, and History labels them **via** the key's name. Deleting a user revokes every key they created.

The key starts with `spl_` and is shown **once**. Spooler stores only a hash of it. Lost it? **Revoke** it and create a new one; revoking takes effect at once. Spooler holds up to 20 keys.

**Rotate** replaces a key without a gap: it shows a new key once, and the old key keeps working for 24 hours so you can update the program, then stops. The list shows when it expires. A key that is already being replaced can't be rotated again.

Give every program its own key, so you can revoke one without breaking the others.
