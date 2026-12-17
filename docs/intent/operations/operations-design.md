---
parent: high-level-design
prefix: OPS
---

# Operations

## Context and Design Philosophy

Operations covers everything that gets the agent from a commit to a running, trustworthy process on a host: the pre-flight check an operator runs before the first start, the container image, the CI gate on pull requests, the publish pipeline on `main`, and the dependency policy that keeps all of it current without hand work.

Principles:

- **Merge means ship.** A push to `main` produces a published, signed, multi-architecture image with attestations. There is no separate release step.
- **Current by default.** Renovate automerges every non-major update once the release is seven days old; humans review majors and the weekly lockfile maintenance PR. The policy lives in the shared preset `github>chainringlabs/renovate-config`. uv enforces the same seven days on its own resolutions (`exclude-newer` in `pyproject.toml`), which covers transitive dependencies and manual `uv lock` runs.
- **Nothing secret in the image.** Credentials, the OAuth token, the label file, and the environment are mounted or injected at run time. The image contains code and dependencies only.
- **Tell the operator before spending money or time.** `verify_setup.py` checks the host and sends exactly one tiny paid decision so a bad key or empty account is found before the loop starts.

## Pre-flight: `verify_setup.py`

Runs five numbered check groups and prints a pass/fail line for each:

1. **Python version** at least 3.14.
2. **Required files**: `credentials.json` and the label file at `CLASSIFIER_CONFIG_PATH`. When the label file is present it is also opened: it must have labels and a description for every label; a leftover `classification_prompt` key earns a note that it can be removed.
3. **Environment**: `OPENROUTER_API_KEY` is set and is not a placeholder (contains `xxxx` or equals `your_openrouter_api_key`).
4. **Dependencies**: `google.auth`, `google_auth_oauthlib`, `googleapiclient`, `httpx2`, and `dotenv` import.
5. **Decisions endpoint**: when dependencies import, construct a `JevClassifier` with one probe label and send one decision (about $0.00002). On failure, HTTP 401 or 403 earns a hint that the key was rejected, 402 that the account has no credits.

Exit 0 with the run command when every check passes; otherwise exit 1 with a pointer to the README.


## Container Image

Two stages, both on Chainguard Python images pinned by digest, taken from the 3-day-delayed
copies that chainringlabs/base-images publishes (`ghcr.io/chainringlabs/base/python{,-dev}:aged`):

| Stage | Base | Does |
|---|---|---|
| builder | `ghcr.io/chainringlabs/base/python-dev:aged` | copies `uv` from the pinned `ghcr.io/astral-sh/uv` image; `uv sync --frozen --no-dev --no-install-project` into `/app/.venv` with bytecode compiled and Python downloads disabled; creates `/app/data`; chowns `/app` to `nonroot` |
| runtime | `ghcr.io/chainringlabs/base/python:aged` | copies the venv and data dir from the builder; copies root-level `*.py`; sets `PATH` to the venv and container defaults for the Gmail paths, headless mode, label file path, and state file; `CMD ["python", "main.py"]` |

Container defaults: `GMAIL_CREDENTIALS_PATH=/app/credentials.json`, `GMAIL_TOKEN_PATH=/app/token.json`, `GMAIL_HEADLESS_MODE=true`, `CLASSIFIER_CONFIG_PATH=/app/classifier_config.json`, `STATE_FILE=/app/data/.email_state.json`.

The runtime image is distroless: no shell, no package manager. The process runs as the image's `nonroot` user. There is no `HEALTHCHECK`.

`.dockerignore` excludes the environment file, credentials, token, tests, documentation other than the README, Docker files, caches, and agent tooling directories. Because the Dockerfile copies `*.py`, the two operator scripts are present in the image.

`docker-compose.yml` runs the image with `restart: unless-stopped` as the host user that owns the mounted files (`${UID:-1000}:${GID:-1000}`), mounts `credentials.json` and `classifier_config.json` read-only, mounts `token.json` read-write because the agent rewrites it whenever it refreshes the access token, mounts `./data` read-write for the ledger, loads the environment file, sets `LOG_LEVEL=INFO`, and declares CPU and memory limits under `deploy.resources`.

## Pull-Request Gate: `test.yml`

Three jobs on every pull request:

- **test**: `astral-sh/setup-uv` with lock-keyed cache; `uv python install`, which reads `.python-version`; `uv sync --frozen`; `pytest tests/ -m unit` with coverage to terminal, XML, and HTML; upload to Codecov (non-fatal); upload the HTML report as an artifact; fail if XML line coverage is below 90%.
- **lint**: flake8 twice, first failing the job on syntax errors and undefined names only (`E9,F63,F7,F82`), then reporting everything else at `--max-complexity=10 --max-line-length=127` with exit-zero; then `black --check --diff`.

- **build**: Buildx; build the image for `linux/amd64` with GitHub Actions cache and `push: false`, so Dockerfile and lockfile regressions fail the pull request.

**Pinned Python.** `.python-version` names the exact Python version for local shells, the `test` and `lint` jobs and the shared supply-chain scan. The base images take theirs from a digest, so the shared workflow lint compares the two and fails the pull request when their `major.minor` differ: the tests run on the Python that ships. `requires-python` is a separate, lower floor.

Only tests marked `unit` run. `integration` and `slow` markers are declared in `pyproject.toml` with no tests behind them.

## Supply-chain scan: `supply-chain.yml`

The scan is the organization's shared workflow in `chainringlabs/ci`, called at a pinned commit; this repository holds only the callers and the OSV allowlist (`osv-scanner.toml`, currently empty). It exports the frozen lockfile with `uv export --frozen` and runs a Socket Security scan when `SOCKET_SECURITY_API_KEY` is present (skipped otherwise, so bot-authored PRs that lack secrets still pass). What else runs depends on the event:

- **Pull requests** (`supply-chain.yml`): OSV scans the pull request's `uv.lock` and the base branch's, and fails only on vulnerabilities the pull request introduces, so an advisory against a dependency already on `main` does not block unrelated work.
- **Push to `main`** (first job of `docker-publish.yml`), **every Monday and manual dispatch** (`supply-chain.yml`): OSV fails on any known vulnerability in `uv.lock`, and pip-audit audits the exported requirements. The weekly run is where an advisory against an already-merged dependency surfaces.

## Publish Pipeline: `docker-publish.yml`

On push to `main`:

1. **Supply chain**: the full scan described above.
2. **Build and push** (needs step 1; done by the organization's shared publish workflow in `chainringlabs/ci`, called at a pinned commit, which signs as itself with this repository recorded as the source): Buildx; log in to GHCR with the workflow token; tags `latest` and `sha-<sha>`; build `linux/amd64` with GitHub Actions cache; push.
3. **Sign and attest**: cosign keyless signature on the pushed digest; SPDX SBOM generated by `anchore/sbom-action` and attested with `actions/attest`; build provenance attested with `actions/attest-build-provenance`; both pushed to the registry.

`ghcr-retention.yml` runs every Monday (and on demand): keep `latest` plus the five most recent tagged versions, delete untagged versions.

## AI Review: `codex-review.yml`

`codex-review.yml` calls the organization's shared Codex review workflow (`chainringlabs/ci`, pinned by commit) when a pull request is opened, reopened, marked ready or pushed to. It gives each pull request a second opinion from a model of a different vendor than the agent that writes most of the code, posted as a new comment for each reviewed commit, with the earlier ones collapsed as outdated. It is advisory: its checks (`review / Review` and `review / Comment`) are not required, and a failed or mistaken review blocks nothing. The shared workflow treats the pull request as untrusted text. Its `Review` job can only read the repository and runs OpenAI's Codex action with no network, sending its requests to OpenRouter under the organization's `OPENROUTER_API_KEY` secret, which the caller passes by name. Its `Comment` job, the only one whose token can write to the pull request, runs no code from it. Draft pull requests, bot-authored ones and ones from forks are skipped, and a new commit cancels the review of the one before it.

## Dependency Policy: `renovate.json`

- Semantic commits, dependency dashboard, no rate limiting, New York timezone, runs weeknights and weekends.
- Pin Docker digests. Digest updates automerge at any time with no release-age wait.
- Minor and patch updates are grouped into one PR, wait 3 days after release, and automerge (branch automerge for Docker).
- Major updates are never automerged and are labeled `major-update`.
- The Chainguard builder and runtime images are grouped so they always move in one PR and the venv built on one matches the Python in the other.
- Lockfile maintenance runs before 4am on Mondays. Vulnerability alerts are enabled and labeled `security`.

## Decisions & Alternatives

| Decision | Chosen | Alternatives Considered | Rationale |
|----------|--------|------------------------|-----------|
| Base images | Chainguard Python `latest` and `latest-dev`, distroless runtime, digest-pinned, builder and runtime moved together | `python:slim`; Alpine; a single-stage image | Minimal attack surface and no shell in the runtime. Chainguard's public images publish only the `latest` tags, so the minor Python version is held by the digest pin and by the lockstep Renovate group, which exists so the venv copied from the builder always matches the runtime Python (`renovate.json` rule description). |
| Dependency install | `uv sync --frozen --no-dev --no-install-project` from the committed lockfile, bytecode compiled | `pip install -r requirements.txt`; installing the project as a package | The lockfile is the source of truth and Renovate maintains it; `--frozen` guarantees the image matches it exactly; no dev tools in the runtime; precompiled bytecode shortens startup. |
| Runtime user | `nonroot` in the image; the compose definition and the documented `docker run` override it with the host user that owns the mounted files | root; `nonroot` everywhere | Least privilege. The token is owner-only (`0600`, gmail-intake) and the ledger directory belongs to the host user, so the container must run as that uid to read the token, rewrite it on refresh, and write `/app/data`. The image's `nonroot` user (uid 65532) owns neither. |
| Secrets and config delivery | Volume mounts and environment injection, nothing baked into the image; credentials and the label file read-only, the token read-write | Build credentials and config into the image; mount the token read-only | Credentials and tokens must never be in a shippable artifact; the label file could be baked but is mounted for consistency (DEPLOYMENT "Security Best Practices"). The agent rewrites the token after every refresh, which happens at each start because a stored access token has expired by then, so a read-only token mount fails the start. |
| Health check | None | `HEALTHCHECK` on a heartbeat file; an HTTP liveness endpoint | Docker and Compose do not restart an unhealthy container on their own, so a `HEALTHCHECK` would only change what `docker ps` shows. Not worth an agent-runtime change until a hung loop is actually observed. |
| Publish trigger | Every push to `main`, gated by the supply-chain scan | Tagged releases; manual dispatch | One operator, one deployment: the newest `main` is the release. Scans run first so a vulnerable lockfile cannot ship. |
| Scan mode on pull requests | OSV diff: fail only on vulnerabilities the pull request introduces; full scan on `main` and weekly | Full scan on every pull request; no pull-request scan | A full scan on pull requests blocks unrelated work the day an advisory lands against a dependency already on `main`; no scan lets a vulnerable new dependency reach `main` before anything looks. The weekly run keeps `main`'s own state visible. |
| Where the scan logic lives | The organization's shared workflow (`chainringlabs/ci`), pinned by commit | A copy in this repository | One reviewed scan for every repository; a change reaches this one only when its pin is raised. |
| Image trust | Keyless cosign signature plus SBOM and provenance attestations | Unsigned images; key-based signing | Verifiable images with no key to manage; GitHub's OIDC identity is the signer. |
| Architectures | `linux/amd64` only | amd64 and arm64 | The agent runs on one x86 host; an arm64 build and the QEMU step it needs add CI time for an image nobody pulls. |
| Image retention | Keep `latest` and five tagged versions, delete untagged, weekly | Keep everything; keep by age | Bounds registry storage while leaving enough history to roll back a few merges. |
| Renovate posture | Shared preset: automerge non-majors after 7 days; majors and lockfile maintenance need review; digests immediately | Review everything; automerge everything | Non-major updates on a small single-user service are low risk and high volume; majors can need migration work; the 7-day wait lets a compromised release be caught before it is installed (rule descriptions in the shared preset). |
| Coverage floor | 90% line coverage on pull requests | 75%; no floor; a floor at the current 95% | The suite sits at about 96%, so 75% would let a quarter of the code lose its tests before CI noticed. 90% leaves room for ordinary churn while catching a real drop. |
| Lint severity | flake8 fails only on syntax errors and undefined names; style findings are advisory; black is enforced | Fail on every flake8 finding | Formatting is objective and black decides it; style warnings are informative (workflow comments, `test.yml`). |
| PR gate scope | Tests, lint, and an image build without push | Tests and lint only | A Dockerfile or lockfile regression should fail the pull request, not the first push to `main`. |
| Pre-flight probe | Send one real decision request | Only check that the key is non-empty; list models | Jev does not appear in OpenRouter's text-model listing, so the only end-to-end proof is a real decision; it costs about $0.00002 (docstring, `verify_setup.py:105`). |
| Standing of the AI review | An advisory comment; its checks are not required | A required check; a review that requests changes | Its accuracy on this codebase is unmeasured. As a gate, a model's mistake or a provider outage would block merges, Renovate's auto-merge among them. |

## Open Questions & Future Decisions

### Resolved
1. ✅ Build for `linux/amd64` only; the deployment has no ARM hosts.
2. ✅ The pull-request coverage floor is 90%.
3. ✅ The image is built, without pushing, on every pull request.
4. ✅ The obsolete compose `version` key is gone, and `GMAIL_HEADLESS_MODE` is set only in the Dockerfile.
5. ✅ No container health check for now: nothing would act on it (see the Decisions table).
6. ✅ The runtime tracks Chainguard's `latest` tag by digest; that is intended, since no versioned public tag exists.
7. ✅ The dead coverage-badge step is removed; `mypy` is dropped from the dev dependencies rather than carried unenforced.
8. ✅ `verify_setup.py` no longer requires an environment file to exist; it checks the variables themselves.
9. ✅ DEPLOYMENT.md is trimmed to the Gmail token, Docker Compose, and systemd; the ECS and Kubernetes templates and the unverified console-flow instructions are gone.
10. ✅ `setup_token.py` stays in the image; harmless, and `verify_setup.py` beside it is useful.
11. ✅ The Renovate rule for `postgres`, `nginx`, and similar images is removed.

### Deferred
_None._

## References

- `verify_setup.py`, `Dockerfile`, `docker-compose.yml`, `.dockerignore`
- `.github/workflows/test.yml`, `docker-publish.yml`, `supply-chain.yml`, `ghcr-retention.yml`, `codex-review.yml`
- `renovate.json`, `osv-scanner.toml`, `.flake8`, `pyproject.toml`
- README.md: "Docker Deployment"; DEPLOYMENT.md; TESTING.md: "Continuous Integration"
- Consumers of the container defaults: `docs/intent/agent-runtime/agent-runtime-design.md` (Configuration)
