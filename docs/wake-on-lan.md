# Waking devices with Wake-on-LAN

**Devices → Manage capabilities:** On a switched-on desktop in the same LAN,
allow both **Requests to this desktop** and **Wake devices on the local
network**. The new capability is off by default. This desktop needs the current
Lumen connection service; its window does not have to be open.

On the target device, open **Set up Wake-on-LAN**: store the sending device, the
Ethernet MAC and the broadcast address of its local network. After that, **Wake
device** is available. The network address depends on the actual subnet;
`192.168.1.255` is only an example for `192.168.1.0/24`.

Wake-on-LAN has to be supported by the target and enabled in firmware and
operating system. Devices without power or without the corresponding network card
support cannot be started this way. Wi-Fi needs its own hardware and driver
support. This is no PXE restart and no replacement for remote control of a frozen
operating system on a device that is already switched on.

A VPS does not have to reach the private LAN directly: the paired sender fetches
the task through the existing outgoing HTTPS connection and sends locally.
No UDP port forwarding to the internet, no Docker host network required. Without
a suitable switched-on sending device this function is not available.

## Behavior and limits

- Own paired target and sending devices; no access to other users' devices, not
  even solely because of the server administrator role.
- The sender needs `desktop` and the explicitly granted capability `wake`.
  The configured target must not be the sender itself. Before every new request,
  the sender must have been connected within the last 90 seconds.
- Fixed task: 102-byte magic packet, UDP port 9, with a valid unicast MAC.
  The local service verifies with `ip -j -4 addr show up` that the broadcast
  address can be assigned to exactly one directly connected IPv4 network/source
  address, and binds the socket to it. No URLs, DNS resolution, shell texts or
  freely selectable ports or packet data. No additional Python package needed.
- Configuration and rights are checked again before sending. Removing or changing
  the configuration makes open tasks invalid. Packets already sent cannot be
  recalled.
- UUID receipt, five minutes expiry time, at most one new attempt per target in
  30 seconds and the existing limit of five open requests per sender. The local
  receipt is stored before execution. A lost response or crash starts no
  automatic retry; such an outcome stays unconfirmed.
- “Wake signal sent” only means successful local sending. Only a renewed
  authenticated connection of the target results in “Device connected again”.
  An attempt started again manually is a new deliberate action.

Migration 043 extends the existing device and desktop task data. It is additive;
before rolling back to old clients, withdraw `wake` and let open wake tasks
expire, because old clients do not know this new fixed task. Settings are not
activated automatically; no personal MAC addresses are collected.

Checks: API isolation, rights and revocation, configuration change, offline
sender, receipts, packet bytes, port and source binding and network limits; no
second packet on a lost completion response. Browser: setup, sending, receipt,
removal, DE/EN and 390/768/1440 px. The HTTPS live test uses the installed
connector with temporary accounts; only the packet sending is replaced. Actually
waking a physical device remains a hardware-dependent test after personal setup.

References: [NetworkManager Wake-on-LAN](https://networkmanager.dev/docs/api/latest/settings-802-3-ethernet.html),
[Linux devices and wake capability](https://cdn.kernel.org/doc/html/latest/driver-api/pm/devices.html).

Installation acceptance: 16 affected API/connector regression checks and the
browser check passed. A real HTTPS task with the installed connector file,
synthetic target and sender, idempotent receipt, packet sending intercepted once,
completion and withdrawn configuration passed. API and web source and bundle
hashes match. Connector copies compared and backed up before the update; no
personal share or wake configuration created automatically.
