# Home Assistant

Home and building automation on the device: dashboards, automations, scenes and thousands of integrations (lights, climate, energy meters, cameras).

## What you need

- A 64-bit device (amd64 or arm64) with at least 1 GB of memory for Home Assistant and 2 GB of disk.
- The owner password, set in the install form.
- A device type whose Host access settings allow the **device's network** (under Devices).

## First sign-in

Open the app's web page from Installed apps (give it a web address when you install it) and sign in as `admin` with the password from the install form. MeteorHub creates this owner account before the web page opens, so nobody on the device's network can claim it first. Home Assistant then asks for the rest of its setup: home location, units and analytics.

Changing the password in the app's settings in MeteorHub changes it in Home Assistant and signs out every session of `admin`. A password changed on Home Assistant's own page is kept until you change the one in MeteorHub. If you rename the account `admin`, MeteorHub no longer changes its password; the app's log says so.

## What is tested

- In CI: the app renders and passes the catalog checks.
- The image is run with these settings: the owner account exists before the web page opens, the page refuses to create another first account, the form's password signs in through a proxy, the old one does not after a change, a password changed in the app survives a restart, and a first start cut short recovers.
- In CI: a Zigbee device announced on the local broker appears in Home Assistant.
- On real devices: not yet. The app stays **beta** until it is.

## Notes

- Runs on the device's own network, so it finds devices in the home by itself (mDNS, UPnP): look under Settings, Devices & services. The device must be on the same network as they are; devices on a guest network or another VLAN are not found.
- Zigbee: devices paired in Zigbee2MQTT from MeteorHub on the same device show up by themselves. MeteorHub adds the MQTT integration, connected to the device's local broker, unless you set up MQTT yourself or removed it.
- Port 8123 of the device must be free.
- The web address reaches Home Assistant through a proxy, so at each start MeteorHub turns on `use_x_forwarded_for` and trusts private addresses (`trusted_proxies`) in Home Assistant's web settings (`.storage/http`), unless they are set already. Home Assistant no longer reads them from `configuration.yaml`. If you change them on its page, keep those two settings.
- USB sticks for Zigbee or Z-Wave belong to the Zigbee2MQTT and Z-Wave JS UI apps, not to Home Assistant here.
- Its configuration, history and integrations stay in the app's data on the device. Uninstalling with data deleted removes them. They hold its login for the local broker too, so treat a copy as a secret.
