# Icecream on OpenShift

The runbook for the two Icecream pods, and the files it uses:

| File | What it is |
|---|---|
| `icecream.yaml` | Template: the backend (`icecream-backend`, port 3000), the nginx frontend (`icecream-frontend`, port 8080), their Services, the ConfigMap `icecream-config` and the Route for `HOST` |
| `legacy-route.yaml` | Template: one Route from an old host (the portal's, the migration tool's) to the same frontend |
| `values.example.env` | The Template's parameters, with placeholders. Copy it to a private `values.env` |
| `secrets.example.env` | The keys of the Secret `icecream-secrets`, with no values. Copy it to a private `secrets.env` |

`tests/test_openshift_deploy.py` keeps these files in step with each other and with the settings
the backend reads. Applying anything to a cluster is a separate decision (ICE-23); nothing here
does it by itself.

What the Template leaves out, on purpose:

- **The Secret.** Applying a Secret with no values would blank the real one on every upgrade, so
  the Template reads `icecream-secrets` and the Install step creates it. Its keys are
  `GRAFANA_ADMIN_TOKEN`, `SESSION_SECRET`, `SQL_USER`, `SQL_PASSWORD` and the optional
  `MIGRATION_STATUS_TOKEN`; a missing key stops the pod with "couldn't find key".
- **One Route per old host.** A Template cannot repeat an object, so `legacy-route.yaml` is
  rendered once for each host of `LEGACY_HOSTS`.
- **Sizing, a pull secret, SQL encryption and the session timings.** They keep the code's
  defaults. To change one, edit `icecream.yaml` and the test that guards it.

## Install

You need:

- `oc` 4.14 or later, logged in with the `edit` role (`oc whoami`), and the Icecream checkout at
  the release commit: the Templates must come from the same commit as the images.
- Both images, built from that commit and pushed to a registry the cluster can pull from, and
  their digests: `oc image info <registry>/<repository>:<tag>` prints `Digest:`. If the registry
  needs credentials, link its pull Secret once: `oc secrets link default <pull-secret> --for=pull -n "$NS"`.
- The project that holds the log collector (alerts-bi-admin's README, "Ship logs to
  Elasticsearch"), with its NetworkPolicy admitting `app: icecream-backend` (the admin commit that
  names it). Without the collector Icecream works, and logs `log.forward_failed`.
- A database that alerts-bi-admin's migrations have been applied to. Icecream has none of its own,
  and `/healthz` answers 503 until they are applied.
- A Grafana service-account token, a SQL login and a session secret (`secrets.example.env`).

```bash
BACKEND_REPO=/path/to/icecream-backend        # checkout at the release commit
VALUES_DIR=/path/to/private/icecream-values   # private directory outside every repository
NS=alerts-bi                                  # the project that holds the log collector
cd "$BACKEND_REPO/deploy/openshift"
oc get project "$NS"                          # Expect: the project is listed
```

1. Make the two value files and fill them in. Each example states its format rules: no quotes, no
   comment after a value.

   ```bash
   mkdir -p "$VALUES_DIR"
   cp values.example.env "$VALUES_DIR/values.env"
   cp secrets.example.env "$VALUES_DIR/secrets.env"
   ```

   In `values.env`, replace every `example.internal` value. `ORIGIN` is `https://` and `HOST`;
   the old hosts need no entry there, because the backend accepts a request from the host it was
   sent to.

2. Create the Secret from `secrets.env`, then delete the filled file. Nothing prints a value.

   ```bash
   oc create secret generic icecream-secrets -n "$NS" --from-env-file="$VALUES_DIR/secrets.env" \
     --dry-run=client -o yaml | oc apply -n "$NS" -f -
   rm "$VALUES_DIR/secrets.env"
   ```

   Expect `secret/icecream-secrets created`.

3. Render the Template and look before you apply. `--ignore-unknown-parameters` is for
   `LEGACY_HOSTS`, which step 5 reads.

   ```bash
   oc process --local -f icecream.yaml --param-file "$VALUES_DIR/values.env" --ignore-unknown-parameters -o yaml > "$VALUES_DIR/icecream.rendered.yaml"
   grep -c '@sha256:' "$VALUES_DIR/icecream.rendered.yaml"
   ```

   Expect `2`: both images are pinned by digest.

4. Apply it.

   ```bash
   oc apply -n "$NS" -f "$VALUES_DIR/icecream.rendered.yaml"
   oc rollout status deployment/icecream-backend -n "$NS" --timeout=5m
   oc rollout status deployment/icecream-frontend -n "$NS" --timeout=5m
   ```

   Expect `successfully rolled out` twice. A backend pod that stays `0/1` is not ready because
   `/healthz` answers 503: go to "Check".

5. Make one Route for each old host (NF-8). They go to the same frontend Service, so an old
   bookmark opens Icecream, and the app maps the old address to its page.

   ```bash
   LEGACY_HOSTS=$(sed -n 's/^LEGACY_HOSTS=//p' "$VALUES_DIR/values.env")
   for host in ${LEGACY_HOSTS//,/ }; do
     oc process --local -f legacy-route.yaml -p "LEGACY_HOST=$host" -p "ROUTE_NAME=icecream-legacy-${host//./-}" -o yaml | oc apply -n "$NS" -f -
   done
   ```

   Expect one `route.route.openshift.io/icecream-legacy-<host> created` line for each host. To
   drop an old host later, `oc delete route icecream-legacy-<host, dots as dashes> -n "$NS"`.

6. Run "Check". Keep `values.env` and `icecream.rendered.yaml`: "Rollback" needs the digests in
   them.

## Upgrade

Take the new digests from the release's images, and apply the same way. Run alerts-bi-admin's
migrations first when the release needs a newer schema: a backend that finds a table or column
missing answers `/healthz` with 503 and stays out of the Service.

```bash
cp "$VALUES_DIR/values.env" "$VALUES_DIR/values.previous.env"
# edit BACKEND_IMAGE and FRONTEND_IMAGE in values.env, nothing else
oc process --local -f icecream.yaml --param-file "$VALUES_DIR/values.env" --ignore-unknown-parameters -o yaml > "$VALUES_DIR/icecream.rendered.yaml"
oc diff -n "$NS" -f "$VALUES_DIR/icecream.rendered.yaml"   # expect the two image lines to differ
oc apply -n "$NS" -f "$VALUES_DIR/icecream.rendered.yaml"
oc rollout status deployment/icecream-backend -n "$NS" --timeout=5m
oc rollout status deployment/icecream-frontend -n "$NS" --timeout=5m
```

- The backend is replaced with `Recreate`: it is down for the few seconds between the old pod
  stopping and the new one passing `/healthz`, and it asks Grafana for every rule again.
  Sessions are in SQL Server, so nobody signs in again.
- A changed Secret or ConfigMap is read only when a pod starts. After step 2 or an edited
  `values.env`, `oc rollout restart deployment/icecream-backend -n "$NS"`. Changing
  `SESSION_SECRET` signs everyone out.
- Then run "Check".

## Check

1. Both pods are ready.

   ```bash
   oc get pods -n "$NS" -l app.kubernetes.io/part-of=icecream
   ```

   Expect `icecream-backend-…` and `icecream-frontend-…`, both `1/1 Running`.

2. `/healthz` answers from inside the backend pod. The frontend sends only `/api/` to the backend,
   so `https://<HOST>/healthz` is the app's page, not this check.

   ```bash
   oc exec -n "$NS" deploy/icecream-backend -- python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:3000/healthz').read().decode())"
   ```

   Expect `{"status":"ok"}`. A `503` (`schema_missing`) means SQL Server can't be reached or a
   table or column is missing: `oc logs -n "$NS" deploy/icecream-backend` names the table and
   never a value. Apply alerts-bi-admin's migrations, or fix `SQL_*`.

3. Sign-in. Open `https://<HOST>/` and sign in with your own Grafana account. Expect the list of
   your teams. A Grafana error on the sign-in page means `GRAFANA_URL` or the token is wrong:
   `oc logs -n "$NS" deploy/icecream-backend` says which call failed.

4. One team's Rules. Open a team, then its Rules page. Expect its folders and rules with today's
   states. Reload the page, and open a rule's address in a new tab: both show the same page, not
   an nginx error (an address that is not a file answers `index.html`).

5. The old hosts. Open `https://<each LEGACY_HOSTS entry>/`. Expect the same sign-in page.

6. The logs. After a few requests, records in the data stream `<prefix>-icecream` (alerts-bi-admin's
   README, "Check that records reach Elasticsearch").

## Rollback

Put the previous digests back and apply. Icecream owns no schema (the tables are
alerts-bi-admin's, and a rollback does not undo a migration), so the tables and their rows stay
as they are.

```bash
cp "$VALUES_DIR/values.previous.env" "$VALUES_DIR/values.env"
oc process --local -f icecream.yaml --param-file "$VALUES_DIR/values.env" --ignore-unknown-parameters -o yaml > "$VALUES_DIR/icecream.rendered.yaml"
oc apply -n "$NS" -f "$VALUES_DIR/icecream.rendered.yaml"
oc rollout status deployment/icecream-backend -n "$NS" --timeout=5m
oc rollout status deployment/icecream-frontend -n "$NS" --timeout=5m
```

Then run "Check". If `values.previous.env` is gone, `oc rollout undo deployment/icecream-backend -n "$NS"`
(and the same for `icecream-frontend`) goes back one revision; it leaves the file out of step with
the cluster, so restore the digests in `values.env` afterwards.

## Import the old registry at cutover

The old migration tool kept its registry in a SQLite file, `migrations.db`. At cutover it is
imported once into SQL Server, and then Grafana's folders are scanned for copies made before any
registry existed. Both commands run in the backend pod, with the settings the service runs with.
They print counts only; an error prints one fixed line and exits non-zero.

1. Scale the old tool to zero (`oc scale deployment/<its name> --replicas=0` in its project) and
   wait until its pod has stopped. A tool that stopped cleanly leaves `migrations.db` alone in
   its folder, with no `-wal` file beside it. Copy the file out of its volume.
2. Copy it into the backend pod's `/tmp`, which is writable (the root filesystem is read-only):

   ```bash
   oc exec -i -n "$NS" deploy/icecream-backend -- sh -c 'cat > /tmp/migrations.db' < migrations.db
   ```

3. Import it, then seed. The order matters: a pair the old tool recorded in the same folder is not
   written again, and seed rows never date a migration earlier than imported rows already date it.

   ```bash
   oc exec -n "$NS" deploy/icecream-backend -- python -m icecream import-registry /tmp/migrations.db
   oc exec -n "$NS" deploy/icecream-backend -- python -m icecream seed-registry
   ```

   Expect `read N, inserted N, already there N`, then `seeded N migration(s)`. Run again, the
   import inserts nothing and reports every row as already there; it changes and deletes nothing.
   When Grafana can't be reached `seed-registry` writes nothing: fix `GRAFANA_URL`, run it again.

4. Remove the copy: `oc exec -n "$NS" deploy/icecream-backend -- rm /tmp/migrations.db`.
