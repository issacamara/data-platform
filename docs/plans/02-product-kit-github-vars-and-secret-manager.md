# Plan 2: GitHub variables and Secret Manager in the data product kit

**Executed in:** the data product project (`data-product-kit-v2`, then each generated product repo). **Pairs with:** [01-product-secrets-in-secret-manager.md](01-product-secrets-in-secret-manager.md). Do plan 1 steps 1 to 3 first, or at least agree its secret and key names.

## Goal

1. A generated product repo gets the platform's GCP settings (project, region, zone, workload identity provider, service account) as GitHub variables, with no value written into the template.
2. The product reads every credential from GCP Secret Manager through those settings. No password, token or key in code, config, compose files or tests that run against the platform.
3. CI is GitHub Actions. GitLab and Atlas are gone.

## Decisions already taken

- Demo has **one GCP project and one environment** (`demo`). The kit's `dev/test/prod` project-per-env model stays untouched, and a new `demo` env is added next to it.
- The product signs in to GCP through the platform's existing pool `dp-github` as service account `dp-github-deploy`. No keys.
- Non-secret settings live in **GitHub environment variables** on the product repo. The platform repo's `demo` environment is the source of truth, and a script copies them. (The owner is a personal account, so organization-level variables do not exist.)
- Secrets are read from the platform's `DEMO_*` secrets as they are, through a `source` mapping in the manifest (plan 1 table). No copies.
- Secrets reach the platform VMs by **injection from the workflow** (the existing `DP_SECRET_<REF>` mechanism). The VMs have no service account today, so jobs on them cannot call Secret Manager themselves.

## Contract with the platform (from plan 1)

GitHub environment `demo` variables the product needs, copied from `issacamara/data-platform`:

| Variable | Used for |
|---|---|
| `GCP_PROJECT` | Secret Manager project, hostnames |
| `GCP_REGION` | registry, config |
| `GCP_ZONE` | internal hostnames, IAP tunnel |
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | `google-github-actions/auth` |
| `GCP_SERVICE_ACCOUNT` | email of `dp-github-deploy` |

The platform repo's `GCP_SERVICE_ACCOUNT` (VM lifecycle, `DEPLOYMENT.md` section 6) should be `dp-github-deploy@<project>.iam.gserviceaccount.com`, the account whose lifecycle role is defined in `infra/gcp/bootstrap/main.tf`. Check that before relying on it:

```bash
gh variable get GCP_SERVICE_ACCOUNT --repo issacamara/data-platform --env demo
```

If it prints `dp-github-deploy@...`, copy it like the other variables. If it prints another account, set the product's `GCP_SERVICE_ACCOUNT` to the `dp-github-deploy` email by hand. The product must not use the provisioner, bootstrap or destroyer accounts.

| Product ref | Source secret | Key |
|---|---|---|
| `trino-dq` | `DEMO_ACCESS_PASSWORDS` | `analyst` |
| `ranger-publisher` | `DEMO_ACCESS_PASSWORDS` | `ranger_admin` |
| `nifi-api` | `DEMO_NIFI_SECRETS` | `admin_password` |
| `DEMO_OZONE_SECRETS` | `DEMO_OZONE_SECRETS` | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` |
| `openmetadata-publisher` | `DEMO_PRODUCT_SECRETS` | `openmetadata_jwt` |

Platform endpoints (from `data-platform/deploy/compose`, to confirm in step C1): hosts `dp-<role>.<zone>.c.<project>.internal`; Trino 8443 (https), OpenMetadata 8585, Ranger 6080 (http), NiFi 8443 (https), Airflow 8080, Ozone S3 9878 (http, region `us-east-1`).

---

## Workstream A: pass GitHub variables to the templates

**A1. Template stops baking GCP values.** In `copier.yml` remove `gcp_project_prefix`, `platform_domain` and the registry default that derives from them. Add:

```yaml
github_owner:
  type: str
  default: issacamara
github_repo:
  type: str
  help: Name of the product repo
  default: "dp-{{ domain }}-{{ product }}"
platform_repo:
  type: str
  help: Repo whose `demo` environment holds the platform variables
  default: issacamara/data-platform
registry:
  type: str
  help: Registry host/path; the project is appended at run time
  default: "{{ gcp_region }}-docker.pkg.dev"
```

Keep `gcp_region` only as the default for the repo variable; the workflow reads `vars.GCP_REGION` at run time.

**A2. Workflow reads variables at run time.** Everything GCP-specific in the generated repo comes from `${{ vars.* }}`. Nothing GCP-specific is rendered by Copier. Because Copier and GitHub both use `{{ }}`, wrap workflow expressions in `{% raw %}...{% endraw %}` (or set `_envops` delimiters).

**A3. Script that copies the variables.** Add `template/deploy/scripts/sync_github_vars.sh.jinja` and a Makefile target `gh-vars`:

```bash
#!/usr/bin/env bash
# Copy the platform's non-secret demo variables into this repo's `demo` environment. Idempotent.
set -euo pipefail
platform={{ platform_repo }}
repo={{ github_owner }}/{{ github_repo }}
gh api -X PUT "repos/$repo/environments/demo" >/dev/null     # create the environment
for v in GCP_PROJECT GCP_REGION GCP_ZONE GCP_WORKLOAD_IDENTITY_PROVIDER GCP_SERVICE_ACCOUNT; do
  val=$(gh variable get "$v" --repo "$platform" --env demo)
  case "$v" in GCP_SERVICE_ACCOUNT) [[ $val == dp-github-deploy@* ]] || { echo "$v is $val, expected dp-github-deploy@..." >&2; exit 1; } ;; esac
  gh variable set "$v" --repo "$repo" --env demo --body "$val"
done
```

Requires `gh` signed in with admin on both repos. No secrets pass through this script, only variables.

**A4. Hand the repo identity back to the platform.** The script prints the immutable subject that plan 1 step 2.3 needs:

```bash
id=$(gh api "repos/$repo" --jq .id)
echo "repo:{{ github_owner }}@$(gh api users/{{ github_owner }} --jq .id)/{{ github_repo }}@${id}:environment:demo"
```

Add the printed line to `product_subjects` in `data-platform/infra/gcp/bootstrap` and apply. Until then GCP auth in the product workflow fails with a permission error on impersonation. That is expected.

**A5. Protect the environment.** Require a reviewer on environment `demo` (the platform does the same). The WIF provider already restricts to `refs/heads/main`, so the product workflow can authenticate only from `main`.

## Workstream B: replace GitLab CI with GitHub Actions

- Delete `template/.gitlab-ci.yml.jinja`. Add `template/.github/workflows/ci.yml.jinja`.
- Keep the stages as jobs: lint, validate, unit, generate (all without GCP, run on pull requests), then deploy, integration, publish_governance, drift_check (run on `main`, `environment: demo`, `permissions: {id-token: write, contents: read}`).
- Auth step in the GCP jobs (follow the pin and style of `data-platform/.github/workflows/platform.yml`):

  ```yaml
  - uses: google-github-actions/auth@<same pin as platform.yml>
    with:
      workload_identity_provider: ${{ vars.GCP_WORKLOAD_IDENTITY_PROVIDER }}
      service_account: ${{ vars.GCP_SERVICE_ACCOUNT }}
  - uses: google-github-actions/setup-gcloud@<same pin>
  ```

- Delete the publish step for Atlas (`publish_atlas.py`) and keep Ranger then OpenMetadata.
- `gcloud compute ssh dp-airflow ... --tunnel-through-iap` replaces `dp-airflow-$DP_ENV`. The platform names VMs `dp-<role>` with no env suffix. The deploy account already has IAP and compute viewer roles.
- Update `README.md.jinja`, `docs/runbook.md.jinja`, `Makefile.jinja`, `CODEOWNERS.jinja` and the root `.github/workflows/ci.yml` where they mention GitLab or `.gitlab-ci.yml` (including the yamllint path list).

## Workstream C: call Secret Manager instead of hard-coded values

**C1. Platform endpoints into config, not literals.** Add `template/config/demo.yaml.jinja` and add `demo` to `ENVS` in `common/config.py` and `check_config.py`. Hosts are built at load time from the repo variables, so no project name is in a file:

```yaml
# demo: single GCP project. {suffix} = <zone>.c.<project>.internal, filled by config.load from GCP_ZONE and GCP_PROJECT.
gcp: {project_id: ${GCP_PROJECT}, region: ${GCP_REGION}}
trino:        {host: dp-trino.{suffix},   port: 8443, user: analyst}
openmetadata: {host: dp-catalog.{suffix}, port: 8585}
ranger:       {host: dp-ranger.{suffix},  port: 6080, scheme: http, user: admin, trino_service: ..., hive_service: ..., ozone_service: ...}
nifi:         {host: dp-nifi.{suffix},    port: 8443, user: admin}
ozone:        {s3_host: dp-ozone.{suffix}, s3_port: 9878, scheme: http, volume: s3v, warehouse_bucket: ...}
airflow:      {host: dp-airflow.{suffix}, port: 8080}
spark:        {master_host: dp-spark.{suffix}, master_port: 7077}
```

Confirm the ports and the Ranger service names against `data-platform/deploy/compose/*` and `deploy/ansible/*` before fixing the file. Add `scheme` (default `https`) to `base_url()` in `deploy/scripts/_common.py` and to the Spark S3A endpoint settings, since Ranger and Ozone are plain http. `DP_URL_<SYSTEM>` already overrides everything. Use it to point scripts at an IAP port-forward, because the runner cannot reach private hosts directly.

In `config.load`, expand `${GCP_PROJECT}`/`${GCP_REGION}`/`{suffix}` from the environment and fail loudly if one is missing. Keep `check_config.py`'s "no literal credential" rule: the new `user` entries are names, not secrets, so add `user` to its allow-list.

**C2. Manifest gets a `source`.** Edit `deploy/docker/secrets.manifest.yaml`:

```yaml
secrets:
  - ref: trino-dq
    class: service
    rotation_days: 90
    keys: [password]
    source: {secret: DEMO_ACCESS_PASSWORDS, map: {password: analyst}}
    consumers: [dp_poc]
  - ref: ranger-publisher
    keys: [password]
    source: {secret: DEMO_ACCESS_PASSWORDS, map: {password: ranger_admin}}
    # class, rotation_days, consumers as above
  - ref: nifi-api
    keys: [password]
    source: {secret: DEMO_NIFI_SECRETS, map: {password: admin_password}}
  - ref: openmetadata-publisher
    keys: [jwt]
    source: {secret: DEMO_PRODUCT_SECRETS, map: {jwt: openmetadata_jwt}}
  - ref: DEMO_OZONE_SECRETS            # no source: shared name, used as is
    keys: [AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY]
```

Remove the entries `atlas-publisher`, `gitlab-deploy`, `nifi-sensitive-key`, `airflow-fernet`, `airflow-webserver`, `airflow-db`, `openmetadata-db`, `hive-db`. Before removing the Airflow, Hive and DB ones, open `deploy/docker/compose.{dev,test,prod}.yaml.jinja` (they define an `airflow-webserver` service). If the kit still starts its own Airflow there, delete that service, because the platform runs Airflow and the product only ships a DAG through `apply.sh`.

**C3. `common/secrets.py` honors `source`.** Replace the lookup so the name and key mapping come from the manifest:

```python
def _entry(ref):                       # manifest entry for ref, cached
    return next(m for m in _manifest() if m["ref"] == ref)

def get(cfg: dict, ref: str) -> Secret:
    if ref in _cache:
        return _cache[ref]
    raw = os.environ.get("DP_SECRET_" + ref.upper().replace("-", "_"))   # injected by the workflow: wins
    if raw is not None:
        value = Secret(json.loads(raw))
    else:
        m = _entry(ref)
        src = m.get("source")
        name = src["secret"] if src else naming.secret_name(cfg, ref)
        from google.cloud import secretmanager
        payload = secretmanager.SecretManagerServiceClient().access_secret_version(
            name=f"projects/{cfg['gcp']['project_id']}/secrets/{name}/versions/latest").payload.data.decode()
        data = json.loads(payload)
        value = Secret({k: data[v] for k, v in src["map"].items()} if src else data)
    for v in value.values():
        register_secret(str(v))
    _cache[ref] = value
    return value
```

Keep the `Secret.__repr__` redaction and the `register_secret` log masking exactly as they are. The cache key becomes the ref, because two refs now share one GCP secret. A missing key raises `KeyError`. Wrap it so the message names the secret and key, never a value.

**C4. Callers stop reading a username from the secret.**
- `deploy/scripts/_common.py`, `session()`: basic auth becomes `(c[system]["user"], cred["password"])`.
- `deploy/scripts/run_nifi.py`: `username` from `c["nifi"]["user"]`.
- `deploy/scripts/publish_dq_results.py` and `tests/integration/test_quality_through_trino.py`: already use `c["trino"]["user"]`; no change.
- `common/spark.py`: unchanged. It already reads `jwt` and the two S3 keys through `secrets.get`; only the endpoint scheme from C1 changes.
- `config/schema/config.schema.json`: add `user` to `required` for `ranger` and `nifi`; add optional `scheme`.
- TLS: no truststore secret (plan 1 found no CA; Trino and NiFi are self-signed). Add a `tls_verify` flag to `config/schema/config.schema.json` (default `true`) and set it `false` only in `demo.yaml.jinja`. `_common.session()` and the two Trino call sites read it instead of the hard-coded `/etc/dp/tls/ca.pem`. Log one warning when it is `false`, and note the exception in the runbook.

**C5. Entrypoint and `apply.sh` stop rebuilding secret names in shell.** `deploy/docker/entrypoint.sh` rebuilds `dp-${DP_ENV}-${DP_DOMAIN}-${ref}` itself and would ignore `source`. Replace the loop with the Python resolver, so shell and Python never disagree:

```bash
eval "$(python3 -m {{ package }}.common.secrets --export-env)"   # prints: export DP_SECRET_X='{"..."}'
```

Add a `--export-env` entry point to `common/secrets.py` (prints with `shlex.quote`, no logging). In `apply.sh.jinja` replace `-e GCP_PROJECT={{ gcp_project_prefix }}-${DP_ENV}` with `-e GCP_PROJECT -e DP_SECRET_...` passed through from the workflow (see C6), since the VM has no identity to call Secret Manager itself.

**C6. Workflow injects the secrets to the VMs.** In the deploy and integration jobs, after the GCP auth step, read the secrets the product needs with the same masking as `data-platform/deploy/fetch-secrets.sh` (`::add-mask::`, written to `$GITHUB_ENV`, never echoed), then pass them over the IAP SSH session as `docker run -e DP_SECRET_<REF>`. Do this by calling the product's own resolver (`--export-env`) in the runner so the `source` mapping is applied in one place.

**C7. `check_secrets_exist.py` checks sources.** Use `source.secret` as the name (not `dp-<env>-...`), and for each mapped key confirm it exists in the latest version's JSON (`jq`-style key check, values never printed). `secretAccessor` cannot call `get_secret`, so read the version instead of the secret metadata, as the current `get_secret` call would be denied. Relax the `NAME` regex so shared all-caps names pass. Keep `--offline` validating the manifest only (every non-shared entry needs `source`, `keys` == mapped names).

**C8. IAM file and its test.** Replace `platform/gcp/iam.yaml.jinja` with a statement of what the product expects the platform to grant, since the platform owns the account now:

```yaml
# Owned by the platform repo (infra/gcp/bootstrap). The product only declares what it reads.
service_account: dp-github-deploy
secret_accessor: [DEMO_ACCESS_PASSWORDS, DEMO_NIFI_SECRETS, DEMO_OZONE_SECRETS, DEMO_PRODUCT_SECRETS]
```

Update `tests/unit/test_iam.py` to assert `secret_accessor` equals the set of distinct `source.secret` values plus shared (all-caps) refs in the manifest. Remove the GitLab pool principals.

**C9. Hard-coded values left in tests and compose.**
- `deploy/docker/compose.integration.yaml`: replace `rangerR0cks!`, `openmetadata_password`, `password` with `${…:?}` variables from a gitignored `.env.integration`. These are throwaway local containers, so this is hygiene, not a leak. Keep a `.env.integration.example` with obvious dummy values, and add the baseline entry for it.
- `tests/integration/test_publish_scripts.py`: `rangerR0cks!`, `admin`/`admin`, `Kit-passw0rd!` read from the same env vars.
- `tests/security/test_no_direct_access.py`: `DP_CONSUMER_USER` / `DP_CONSUMER_PASSWORD` are read from the environment already. In CI, fill them from `DEMO_ACCESS_PASSWORDS` (user `analyst`). If a different, lower-privilege user is wanted for the "no direct access" test, create it in the platform first.
- Run `detect-secrets scan` and refresh `.secrets.baseline` after the edits.

## Workstream D: Atlas removal

`grep -ril atlas template copier.yml README.md docs` and remove every hit: `deploy/scripts/publish_atlas.py`, `governance/atlas/typedefs.json`, the `atlas:` config block and schema entry, the generator step in `generate_governance.py`, Atlas attributes in `publish_dq_results.py`/`lineage`, the CI step, the manifest entry, the unit tests, and the docs. Check that no remaining code path calls an Atlas function (run the unit tests).

## Workstream E: verification

1. `copier copy . /tmp/probe --defaults --data domain=telecom --data product=install` (scratch dir), then in the probe: `make lint validate unit`. All green, no GCP needed.
2. `grep -rnE "gitlab|atlas|rangerR0cks|Kit-passw0rd" /tmp/probe` returns nothing outside the allowed test fixture dummies.
3. Unit tests for the new code (small, with assert): `secrets.get` with `source` mapping using a stub client; missing key raises a `KeyError` that does not contain the value; `DP_SECRET_*` override wins; `check_secrets_exist --offline` rejects a manifest entry without `source` and not all-caps.
4. Create the repo from the probe, run `make gh-vars`, add its subject to `product_subjects` in the platform repo (plan 1), then run the workflow from `main`. Expected: the auth step passes, `check_secrets_exist.py` passes, `publish_ranger` and `publish_openmetadata` return 2xx through the IAP tunnel.
5. Confirm in the workflow log that no secret value appears (masking works), including on failure.

## Done when

- [ ] No GitLab or Atlas reference anywhere in the template or kit docs.
- [ ] A fresh repo generated from the kit contains no GCP project name, service account, or credential literal.
- [ ] `make gh-vars` fills the `demo` environment, and the workflow authenticates as `dp-github-deploy` from `main`.
- [ ] Every secret in the manifest resolves through Secret Manager with the `source` mapping, and the unit tests above pass.

## Risks and open points

- **Reachability.** The platform hosts are private. A GitHub runner can reach them only through IAP or the SSH jump host (the platform workflow opens a per-run firewall rule for this). The publish and integration steps therefore need a port-forward and `DP_URL_<SYSTEM>`. Prove this on one script (`publish_ranger.py`) before porting the rest.
- **`main` only.** The WIF provider rejects pull-request refs. Lint, validate, unit and generate must not use GCP.
- **Whole-secret read.** The product account can read all keys inside `DEMO_ACCESS_PASSWORDS` (plan 1 limit).
- **TLS.** Trino and NiFi use self-signed certificates, so the demo sets `tls_verify: false` (step C4). It is an explicit config flag with a logged warning, not a silent `verify=False`. Add a demo CA to the platform playbooks before using this beyond a demo.
- **Ranger and Ozone are http** in the demo. Credentials cross the private network unencrypted. Accepted for a demo.
- **Service account check.** A3 stops if the platform's `GCP_SERVICE_ACCOUNT` is not `dp-github-deploy@...`. In that case set it by hand (contract section).
- I did not run the kit or the platform. Every path, port and key name above comes from reading files, not from a live check.
