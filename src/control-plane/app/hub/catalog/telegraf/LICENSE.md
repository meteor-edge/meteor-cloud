Telegraf is licensed under the MIT License:
https://github.com/influxdata/telegraf/blob/master/LICENSE

MeteorHub runs the official image `telegraf:<version>` unmodified, with our
configuration files (`files/`). Telegraf's plugins are built into it; its OPC UA input
uses gopcua (MIT).
