# Kress Fleet

The integration uses the [official Kress Connect API, version 2026-09-01](https://docs.connect.kress-robotik.com/2026-09-01/api/kress-api/index.html). It reads the mower's last reported activity, battery level, and GPS position every two minutes. The GPS tracker is disabled by default.

## Set up access

For the shared client pilot, see [Shared Kress Fleet OAuth](kress-fleet-shared-oauth.md).

1. Register an OAuth client in the [Kress developer portal](https://id.kress.com/developer). In its redirect URLs, register `https://my.home-assistant.io/redirect/oauth` if you use My Home Assistant. For instances without My Home Assistant, register the Home Assistant URL followed by `/auth/external/callback`.
2. In Home Assistant, add the Kress client ID and secret under **Settings → Devices & services → Application credentials**, using **Landroid Cloud** as the integration.
3. Add **Landroid Cloud**, choose **Kress Fleet**, and approve access at Kress. Enter the numeric user ID of your own Kress account when prompted. Kress's published API requires this ID for location discovery.

An existing Kress configuration that receives the [mower-list HTTP 403](https://github.com/MTrab/landroid_cloud/issues/1174) opens Fleet reauthentication. Complete the Kress consent screen from the Home Assistant repair notification. The integration updates the existing entry after it verifies the account against its known mower serials. Mower, battery and tracker entities keep their serial-based identities.

## API requests

- `https://id.kress.com/oauth/authorize` and `https://id.kress.com/oauth/token` provide authorization code login with S256 PKCE and token refresh. See the [authorization guide](https://docs.connect.kress-robotik.com/2026-09-01/docs/authorization/index.html).
- `https://api.connect.kress-robotik.com/users/{user}/locations` lists the account's locations.
- `https://api.connect.kress-robotik.com/users/{user}/locations/{location}/product-items` lists activated mowers in each location.
- `https://api.connect.kress-robotik.com/product-items/{product-item}` provides the mower's serial number and last reported status.

Fleet control commands, maps, schedules, firmware updates and push updates are outside the initial implementation. To test against hardware, authorize an account in Fleet, compare mower activity and battery against the Fleet app, enable the tracker and check the reported position, then verify that an existing Kress entry with the same mower keeps its entity IDs after reauthentication.
