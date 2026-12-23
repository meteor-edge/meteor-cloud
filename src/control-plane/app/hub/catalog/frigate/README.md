# Frigate

A video recorder for IP cameras that detects people, cars and animals on the device and keeps snapshots and short clips around what it saw. Nothing leaves the site unless you open its web page from MeteorCloud.

## What you need

- A 64-bit device (amd64 or arm64) with 2 GB of memory and disk for recordings (about 1 to 5 GB a day per camera, depending on the stream).
- One IP camera with an RTSP stream on the device's network, and its address with its login: `rtsp://user:password@192.168.1.30:554/stream1`. It is stored as a secret.
- The admin password, set in the install form (at least 12 characters).

## First sign-in

Open the app's web page from Installed apps (give it a web address when you install it) and sign in as `admin` with the password from the install form. Frigate makes the account with a random password at its first start, and MeteorHub sets yours within a minute. Changing the password in the app's settings in MeteorHub changes it in Frigate and signs everyone out; a password changed on Frigate's own page is kept until you change the one in MeteorHub.

## What is tested

- In CI: the app renders and passes the catalog checks, and the end-to-end job starts the image with these settings and signs in with the form's password.
- With a real camera and on real devices: not yet. The app stays **beta** until it is.

## Notes

- This build detects on the CPU: keep the detection size at 1280×720 or less and expect a few frames a second per camera. Builds for Coral, Jetson, NVIDIA and Rockchip accelerators are not offered yet.
- One camera from the form. The configuration is read-only on the device: change it in the app's settings in MeteorCloud.
- Recordings and snapshots stay in the app's data for 10 days. Uninstalling with data deleted removes them.
- Updates from MeteorHub stay on Frigate 0.18.x; a new minor version comes with a new version of the app, since its configuration must move with it.
- Only the login-protected page (port 8971) is published, as plain HTTP on the device (the web address from MeteorCloud is HTTPS). Frigate's internal port 5000 stays inside the container.
