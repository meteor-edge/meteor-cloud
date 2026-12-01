# Mender-friendly OS A/B (shipped)

This plan shipped in a different shape than first sketched: there is no Mender
server and no `mender` deployment provider. A/B OS updates are the `os_image`
release kind on the native provider. The Mender client runs on the device in
standalone mode (the default engine), and Kairos is an optional second engine.

- How to use it: [OS updates](../fleet/os-updates.md)
- Design notes: [OS engines plan](os-engines-plan.md)
