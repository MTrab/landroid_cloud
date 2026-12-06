# Pilot a shared Kress Fleet OAuth client

The shared client uses the same [official Kress Connect API](kress-fleet.md) as a personal client. Users sign in at Kress and approve access. Home Assistant sends the authorization code and its per-flow PKCE verifier to the broker over HTTPS. The broker exchanges them for tokens with Kress and forwards the response. Home Assistant stores the tokens and uses them directly with the Kress Connect API. The broker handles refresh requests the same way and keeps credentials and tokens out of logs.

## Configure the broker

1. Register one OAuth client in the [Kress developer portal](https://id.kress.com/developer). Set its redirect URI to exactly `https://my.home-assistant.io/redirect/oauth`. Use a client dedicated to this broker.
2. Build the image from the repository root with `docker build -t kress-oauth-broker scripts/kress_oauth_broker`. Configure the following values for the container.

   | Variable | Value |
   | --- | --- |
   | `KRESS_CLIENT_ID` | Public ID of the registered Kress OAuth client |
   | `KRESS_CLIENT_SECRET_FILE` | Path inside the container to a mounted secret file readable by UID 65534 |

3. Publish the container's port 8080 through your HTTPS reverse proxy. Keep the token endpoint stable because Home Assistant uses it when an access token expires. Configure the proxy to exclude request and response bodies from logs.

The broker serves only `POST /oauth/token`. It accepts a PKCE authorization code exchange for the registered redirect URI or a refresh token grant. Both requests must contain the configured public client ID. The broker adds its client secret when calling `https://id.kress.com/oauth/token`. Browser login goes directly to `https://id.kress.com/oauth/authorize`.

## Connect a pilot Home Assistant instance

Add the public broker URL and client ID to `configuration.yaml`, then restart Home Assistant. The instance needs the [My integration](https://www.home-assistant.io/integrations/my/) for the shared redirect URI. It is included by `default_config:`.

```yaml
landroid_cloud:
  fleet_oauth:
    broker_url: https://fleet-auth.example.com
    client_id: "your-public-kress-client-id"
```

Add Landroid Cloud, choose **Kress Fleet**, and continue to Kress to approve access. If Home Assistant lists multiple authorization methods, choose **Kress Fleet** for the shared client. Enter your numeric Kress user ID when prompted. A personal OAuth client configured under **Application credentials** remains available.

The pilot needs the above settings on each test instance. Once a shared endpoint is deployed, its public URL and client ID can be distributed with the integration to remove this pilot configuration step.

To validate with a Kress account, check that the browser returns to the Home Assistant setup flow, the entry loads mower state, and it continues polling after the first token expires. To test renewal after access is revoked at Kress, restart the entry after expiry and complete the reauthentication prompt.
