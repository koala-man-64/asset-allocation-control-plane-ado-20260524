# Custom Domain Cutover

This is local-only and does not require contracts repo routing.

## Recommended Topology

Use the UI custom domain as the only public browser origin for broker callbacks:

- `https://app.<owned-domain>/api/providers/schwab/connect/callback`
- `https://app.<owned-domain>/api/providers/etrade/connect/callback`

Do not give Schwab or E*TRADE an API hostname. Keep `asset-allocation-api` on `deploy/app_api.yaml`, keep `ALLOW_PUBLIC_API_INGRESS=false`, and keep `API_PUBLIC_BASE_URL` blank.

The optional API custom hostname is for private UI-to-API routing only:

- `API_PRIVATE_CUSTOM_HOSTNAME=api-int.<owned-domain>`
- UI repo variable after validation: `API_UPSTREAM=api-int.<owned-domain>`
- UI repo variable after validation: `API_UPSTREAM_SCHEME=https`

## DNS And Certificate Inputs

Public UI custom host:

1. CNAME `app` to the generated UI Container Apps FQDN.
2. TXT `asuid.app` to the UI app `customDomainVerificationId`.
3. Set `UI_PUBLIC_HOSTNAME=app.<owned-domain>` in both UI and control-plane Azure DevOps variable groups.
4. Deploy the UI repo so `deploy-ui-runtime.yml` adds and binds the hostname with `az containerapp hostname bind --validation-method CNAME`.

Private API custom host:

1. Bind only after proving the certificate strategy for a private/internal Container App hostname.
2. Prefer BYO/SNI certificate if ACA managed certificate validation is not available for the private-only binding path.
3. Do not change `properties.configuration.ingress.external` on `asset-allocation-api`.

## Control-Plane Variables

Set these together for custom-domain callback cutover:

```text
UI_PUBLIC_HOSTNAME=app.<owned-domain>
BROKER_CONNECTION_AUTH_LINK_BASE_URL=https://app.<owned-domain>
SCHWAB_APP_CALLBACK_URL=https://app.<owned-domain>/api/providers/schwab/connect/callback
ETRADE_CALLBACK_URL=https://app.<owned-domain>/api/providers/etrade/connect/callback
API_PUBLIC_BASE_URL=
ALLOW_PUBLIC_API_INGRESS=false
API_DEPLOY_MANIFEST=deploy/app_api.yaml
```

Then rerun `scripts/ops/provision/provision_entra_oidc.ps1` so Entra allows:

- `https://app.<owned-domain>/auth/callback`
- `https://app.<owned-domain>/auth/logout-complete`

## Validation

```powershell
az containerapp show --name asset-allocation-api --resource-group $env:RESOURCE_GROUP --query "properties.configuration.ingress.external"
az containerapp show --name asset-allocation-ui --resource-group $env:RESOURCE_GROUP --query "properties.configuration.ingress.customDomains"
```

Expected:

- API ingress external is `false`.
- UI custom domain is bound and certificate-secured.
- `https://app.<owned-domain>/ui-config.js` advertises OIDC settings for the custom UI origin.
- UI `/api/providers/{schwab,etrade}/connect/callback` reaches the private API and preserves the broker query string.

## Rollback

If custom DNS, certificate, Entra, or broker portal validation fails:

1. Revert Schwab and E*TRADE callback URLs to the generated UI Container Apps FQDN callback paths.
2. Clear `UI_PUBLIC_HOSTNAME` or set it back to the known-good generated UI hostname in control-plane variables.
3. Restore UI `API_UPSTREAM` to the private API FQDN.
4. Leave `asset-allocation-api` private throughout rollback.
