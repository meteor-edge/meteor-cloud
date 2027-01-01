# Uptime Kuma

Watches websites, services and machines from the device (HTTP, TCP port, ping, DNS, MQTT and more) and alerts by e-mail, chat or webhook when one goes down. Useful to see what the device itself can reach on a site's network.

## What you need

- Any supported device (amd64, arm64 or armv7) with 256 MB of memory free.
- The admin password, set in the install form (8 to 72 characters; accents and emoji count for more).

## First sign-in

Open the app's web page from Installed apps (give it a web address when you install it) and sign in as `admin` with the password from the install form. MeteorHub sets this login before the web page opens, so nobody on the device's network can claim the first account. Changing the password in the app's settings in MeteorHub changes it in Uptime Kuma and signs everyone out. A password changed on Uptime Kuma's own page is kept until you change the one in MeteorHub. If you rename the account `admin`, MeteorHub no longer changes its password; the app's log says so.

## What is tested

- In CI: the app renders and passes the catalog checks.
- The image is run with these settings: the login exists before the web page opens, the page refuses to create another first account, the form's password signs in, and after a change only the new one does.
- On real devices: not yet. The app stays **beta** until it is.

## Notes

- Uses its own SQLite database in the app's data; the "choose a database" page is skipped.
- Monitors run from the device, inside the stack's network: ping and port checks reach the device's LAN, but not other containers' private addresses.
