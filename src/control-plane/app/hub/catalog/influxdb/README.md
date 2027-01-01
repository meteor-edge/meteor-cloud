# InfluxDB 3 Core

A time series database on the device. It keeps the site's own history close by, for dashboards on site and for sites that are often offline. Telegraf (from MeteorHub) can write to it, and so can Node-RED flows and your own apps, over its HTTP API (port 8181).

## What you need

- A 64-bit device (amd64 or arm64) with 768 MB of memory and 2 GB of disk for a start. Size the disk for the history you keep.
- An admin token, set in the install form: `apiv3_` followed by 20 to 100 letters, digits, `-` or `_`. Use a password generator.

## Using it

- Write: `curl -H "Authorization: Bearer <token>" -X POST "http://<device>:8181/api/v3/write_lp?db=site" --data-binary 'temp,room=a value=21.5'`
- Query: `curl -H "Authorization: Bearer <token>" -G "http://<device>:8181/api/v3/query_sql" --data-urlencode "db=site" --data-urlencode "q=SELECT * FROM temp"`
- From MeteorCloud: turn on **Give it a web address** to reach the API over the device's secure tunnel. It is off by default because the API is not a web page.

Port 8181 is plain HTTP, also for Telegraf on the same device: whoever can read the traffic can read the admin token. Use it only on a network you trust; from anywhere else use the web address.

Changing the token in the app's settings makes the new one work and deletes the old one. Tokens you made yourself with `influxdb3 create token` are kept, unless you name one like MeteorHub's own (`meteorhub-` and 12 hex digits).

## What is tested

- In CI: the app renders and passes the catalog checks.
- The image is run with these settings: the form's token writes and queries, requests without it or with another token are refused, a restart keeps it, and after a change only the new one works.
- On real devices: not yet. The app stays **beta** until it is.

## Notes

- Data stays in the app's data on the device (`/var/lib/influxdb3`). InfluxDB 3 Core keeps no limit by itself: create databases with a retention period before you write to them, in the app's container on the device: `influxdb3 create database --retention-period 30d --token <token> site`.
- The usage report to InfluxData is turned off.
