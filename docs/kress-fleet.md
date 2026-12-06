# Kress Fleet

[Issue #1174](https://github.com/MTrab/landroid_cloud/issues/1174) records a
successful Kress login followed by HTTP 403 from the consumer mower list
(`https://api.kress-robotik.com/api/v2/product-items?status=1`) after an account
migrates to Fleet.

The Fleet client needs the current Kress/Positec API specification for sign-in,
mower discovery, and state updates. The public
[Kress Fleet portal](https://fleet.kress.com/) does not link to a developer
specification.

Fleet transport belongs in `pyworxcloud`. A fallback should run once after
the Kress consumer mower-list request returns 403 and after the consumer
connection has closed. Use the same connection path in config flow validation
and entry setup so an existing Kress entry can recover after a Fleet migration.
Other authentication, authorization, and connectivity failures keep their
current Home Assistant error handling. Preserve device identifiers based on
mower serial numbers so existing entities can be matched after migration.
