# Deploying MetricMind on SAP BTP (free trial)

This guide deploys the API to the Cloud Foundry runtime of SAP Business Technology
Platform, with **SAP HANA Cloud** as the database and **XSUAA** for authentication.
Everything below works on a free BTP trial account. Expect about one hour the first time.

```mermaid
flowchart LR
    U[User / AI agent] -->|OAuth 2.0 token| R[CF router]
    X[(XSUAA)] -.issues JWT with scopes.- U
    R --> A[metricmind-api<br/>Python buildpack]
    A -->|sap-xssec checks token + scopes| X
    A -->|hdbcli, TLS| H[(SAP HANA Cloud<br/>tables + REAL_VECTOR)]
```

## 1. Prepare the account

1. Create a trial account at the SAP BTP cockpit and open the trial subaccount.
2. **Cloud Foundry**: make sure the Cloud Foundry environment is enabled and you have a space
   (the trial creates `dev`).
3. **SAP HANA Cloud**: subscribe to *SAP HANA Cloud* tools, create a HANA Cloud instance
   (allow all IP addresses for the trial), and map it to your Cloud Foundry space.
   Wait until the instance is running. Trial instances stop every night; start them again from the tools.
4. Install the [Cloud Foundry CLI v8](https://docs.cloudfoundry.org/cf-cli/install-go-cli.html).

## 2. Create the services

```bash
cf login -a <api-endpoint-from-the-cockpit>          # for example https://api.cf.us10-001.hana.ondemand.com
cf create-service xsuaa application metricmind-xsuaa -c xs-security.json
cf create-service hana schema metricmind-hana
cf services                                          # wait until both say "create succeeded"
```

`xs-security.json` defines two scopes (`Read`, `Admin`), two role templates and two role
collections: `MetricMind_Viewer` and `MetricMind_Administrator`.

## 3. Deploy

```bash
cf push                    # uses manifest.yml
cf logs metricmind-api --recent
```

On the first start `SEED_IF_EMPTY=true` creates the tables in HANA and loads the demo data.
The vector index is built in the `METRIC_EMBEDDINGS` table with the HANA vector engine.

Alternative with an MTA archive: `mbt build && cf deploy mta_archives/metricmind_1.0.0.mtar`.
Or use the **Deploy to SAP BTP** GitHub Actions workflow (add the `CF_*` secrets first).

## 4. Give yourself a role

In the cockpit: *Security → Users → your user → Assign Role Collection →* `MetricMind_Administrator`.

## 5. Call the API with a token

For a quick test, use a service key and the client-credentials flow. This is also how
an AI agent or another service would call the API (machine to machine):

```bash
cf create-service-key metricmind-xsuaa test-key
cf service-key metricmind-xsuaa test-key     # note url, clientid, clientsecret

TOKEN=$(curl -s -u "<clientid>:<clientsecret>" \
  -d grant_type=client_credentials "<url>/oauth/token" | python -c "import sys, json; print(json.load(sys.stdin)['access_token'])")

APP=https://$(cf app metricmind-api | awk '/routes:/ {print $2}')
curl -s $APP/health
curl -s -H "Authorization: Bearer $TOKEN" $APP/v1/metrics
curl -s -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"question": "Which Irish city had the highest average temperature yesterday?"}' $APP/v2/ask
```

The client-credentials token carries the `Read` authority (see `authorities` in
`xs-security.json`). Calls to `/v2/admin/reindex` return 403 with it, which shows the role check working.

## Troubleshooting

| Problem | Fix |
|---|---|
| `no HANA service is bound` | `cf bind-service metricmind-api metricmind-hana && cf restage metricmind-api` |
| App crashes at start, HANA connection refused | The trial HANA instance is stopped. Start it in HANA Cloud Central. |
| 401 on every call | Token is for another XSUAA instance, or expired (1 hour). |
| 403 | The user has no role collection, or the token does not have the scope. |
