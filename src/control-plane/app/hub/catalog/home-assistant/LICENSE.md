Home Assistant is licensed under the Apache License 2.0:
https://github.com/home-assistant/core/blob/dev/LICENSE.md

MeteorHub runs the official image `homeassistant/home-assistant` unmodified. Our start
script and `files/meteor_owner.py` (ours) create the owner account with Home Assistant's
own code. Integrations download their own Python packages, with their own licenses.
