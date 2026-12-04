# marstek-helm

Helm chart for the self-hosted tools around Marstek (Hame) home batteries.
Every component can be switched on or off.

| Component | Default | What it does |
|---|---|---|
| [AstraMeter](https://github.com/tomquist/AstraMeter) | on | Emulates a smart meter (CT002/CT003, Shelly) so the battery follows your own grid measurement |
| p1-mqtt | off | Streams a P1 (DSMR) meter from ser2sock to MQTT, one JSON message per telegram, for AstraMeter's `[MQTT]` powermeter |
| [Marstek offline endpoint](https://github.com/sphings79/Marstek-offline-endpoint) | on | Answers the Venus telemetry upload and time request, so it keeps working without the Marstek cloud |
| [hm2mqtt](https://github.com/tomquist/hm2mqtt) | off | Battery data and controls as Home Assistant entities over MQTT |
| [hame-relay](https://github.com/tomquist/hame-relay) | off | Bridges the Marstek cloud and your MQTT broker, so the app keeps working |
| Mosquitto | off | MQTT broker, if you do not have one |

Device setup over Bluetooth (MQTT, meter IP, local API) is done in the browser with
[hmjs](https://tomquist.github.io/hmjs/); it needs no server.

## Install

```bash
helm install marstek oci://ghcr.io/cjprinse/charts/marstek --version <version> -f my-values.yaml
```

Minimal `my-values.yaml`:

```yaml
astrameter:
  config: |
    [GENERAL]
    DEVICE_TYPE = ct002
    # ... your power meter source, see AstraMeter's config.ini.example
  nodeSelector:
    kubernetes.io/hostname: node-in-battery-lan
offlineEndpoint:
  service:
    loadBalancerIP: 192.168.1.60
```

All options are documented in [`charts/marstek/values.yaml`](charts/marstek/values.yaml).

## Network requirements

- **AstraMeter** uses `hostNetwork`: batteries find the meter through UDP broadcasts,
  which do not cross the pod network. Pin it to a node in the battery's LAN.
- **Offline endpoint** must be reachable by the battery on ports 80 and 443. It gets a
  `LoadBalancer` Service (MetalLB, kube-vip, …) or, with `offlineEndpoint.hostNetwork`,
  the node's own ports. Then point DNS at that IP:
  ```
  address=/marstekcloud.com/192.168.1.60
  address=/hamedata.com/192.168.1.60
  ```
  The battery does not verify the certificate on this path, so the self-signed one is fine.
  Do not redirect the MQTT broker: that connection is certificate-pinned.
- **Mosquitto** and the **hm2mqtt proxy** are reached by the batteries too, so they also
  default to a `LoadBalancer` Service.

## Development

```bash
helm lint charts/marstek -f charts/marstek/ci/default-values.yaml
helm unittest charts/marstek
helm template t charts/marstek -f charts/marstek/ci/all-enabled-values.yaml | kubeconform -strict -summary
```

Commits follow [Conventional Commits](https://www.conventionalcommits.org/), checked by
[cocogitto](https://docs.cocogitto.io) in CI.

## Releasing

Pushes to `main` do not release. To release, run **Actions → Release → Run workflow**:

- `bump`: `auto` (derived from the commits since the last tag), `patch`, `minor` or `major`
- `dry_run`: only shows the next version

The workflow runs `cog bump` (updates `Chart.yaml` and `CHANGELOG.md`, commits, tags `vX.Y.Z`),
pushes, and publishes the chart to `oci://ghcr.io/cjprinse/charts/marstek`.
Pushing a `vX.Y.Z` tag yourself (e.g. after `cog bump --auto` locally) publishes as well.

After the very first publish, open the package `charts/marstek` on GitHub
(Profile → Packages → Package settings) once and set its visibility to **Public**.
