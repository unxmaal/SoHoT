#: The node container that runs the cluster. `desktop-control-plane` is Docker
#: Desktop's; a kind cluster is `<name>-control-plane`. Overridable because the
#: name is the one thing that differs between the two.
CLUSTER_NODE ?= desktop-control-plane
IMAGE_TAG ?= 0.1.0
NAMESPACE ?= lh
#: xdist workers for every parallel suite; on a shared machine pass PYTEST_N=6 (#1722).
PYTEST_N ?= auto
BASE ?= origin/main
#: native: scripts/test-pg.sh's cluster on a Unix socket, no TCP; docker: a container per worktree. #2210
PG_BACKEND ?= native

# Entry points. `make check` is what CI would run and what to run before a commit.
.PHONY: check test test-changed precheck test-slow test-network test-postgres test-postgres-suite test-litellm coverage mutation diagram image secret-gh metrics lint smoke services clean

check: lint test          ## static checks + unit tests (no services needed)

precheck:                 ## the registration ratchets and the tree scans over changed files, each failure with its fix (#1697, #2047)
	uv run --group mcp python -m tests.gauntlet.precheck

test:                     ## unit tests (fast; excludes the model-loading ones), across every core (#720)
	SOHOT_CATCHES=1 uv run --group mcp pytest tests/ -q -n $(PYTEST_N)

test-changed:             ## the tests this branch reaches against origin/main; the whole suite when a shared file changed (#2034)
	@mkdir -p .logs
	SOHOT_FAST_PATH=1 SOHOT_SKIP_NIGHTLY=1 uv run --group mcp python -m tests.gauntlet.scope --base $(BASE) \
	  --out .logs/changed-tests.txt --run python -m pytest tests/ -q -n $(PYTEST_N)

test-slow:                ## the metrics tests: loads multi-GB scorers, minutes
	uv run --group metrics pytest tests/ -q -m slow

test-network:             ## ask third parties whether what they publish is still there
	uv run pytest tests/ -q -m network

test-litellm:             ## the gateway usage callback inside a real LiteLLM proxy (#481)
	. scripts/versions.sh && uv run --group mcp --python 3.12 --with "$$LITELLM_PIN" --with-requirements scripts/locks/litellm.txt pytest tests/ -q -m litellm

coverage:                 ## REPORT coverage, never gate on it; then the diff figure
	uv run pytest tests/ -q --cov=harness --cov=evals \
	  --cov-report=term:skip-covered --cov-report=json
	@uv run python -m harness.covdiff || true

diagram:                  ## check the front page diagram's model against the repo (ARCHIFY=<clone>)
	@test -n "$(ARCHIFY)" || { echo "set ARCHIFY to a clone of github.com/tt-a1i/archify"; exit 2; }
	ARCHIFY_UPDATE_CHECK_DISABLED=1 node "$(ARCHIFY)/archify/bin/archify.mjs" validate workflow \
	  harness/how-it-works.workflow.json --repo-root . --quality showcase

mutation:                 ## NIGHTLY: mutate the core modules, ratchet survivors against the pin
	@mkdir -p .logs
	uv run --group mutation --group mcp gauntlet mutation --config tests.gauntlet.mutation:CONFIG run $(MUTATION_ARGS) \
	  > .logs/mutation.log 2>&1; status=$$?; tail -n 40 .logs/mutation.log; exit $$status

secret-gh:                ## put a GitHub token in the cluster, with no trailing newline
	@# `gh auth token` ends in a newline and `--from-file` keeps it, so the
	@# header becomes "Bearer ghp_xxx\n" and every API call dies with
	@# `invalid header field value for "Authorization"`. tr -d is the fix, and
	@# the token never appears in output, in a manifest, or in git.
	@gh auth token | tr -d '\r\n' | kubectl create secret generic localharness-gh \
	  -n $(NAMESPACE) --from-file=token=/dev/stdin --dry-run=client -o yaml \
	  | kubectl apply -f - >/dev/null
	@echo "localharness-gh updated in namespace $(NAMESPACE)"

image:                    ## build the discovery image and load it INTO the cluster
	docker build -t localharness:$(IMAGE_TAG) .
	@# Docker Desktop's Kubernetes does NOT share the docker image store: the
	@# kubelet's containerd uses the k8s.io namespace and a `docker build` is
	@# invisible to it, so a pod goes to docker.io for a name that only exists
	@# here. This is the same step `kind load docker-image` performs.
	docker save localharness:$(IMAGE_TAG) \
	  | docker exec -i $(CLUSTER_NODE) ctr -n k8s.io images import -
	@docker exec $(CLUSTER_NODE) ctr -n k8s.io images ls \
	  | grep -q "localharness:$(IMAGE_TAG)" \
	  && echo "loaded: localharness:$(IMAGE_TAG)" \
	  || { echo "NOT loaded; the pod will try docker.io" >&2; exit 1; }

metrics:                  ## the four DORA numbers, from git and gh
	uv run python -m harness.dora

test-postgres:            ## the whole suite on a REAL Postgres: a native cluster on a Unix socket, PG_BACKEND=docker for a container (#1507, #2210)
ifeq ($(PG_BACKEND),docker)
	@docker rm -fv $(PG_TEST) >/dev/null 2>&1 || true
	@docker run -d --name $(PG_TEST) -e POSTGRES_PASSWORD=test \
	  -e POSTGRES_USER=discovery -e POSTGRES_DB=discovery -e POSTGRES_INITDB_ARGS="--locale=C --encoding=UTF8" \
	  -p 127.0.0.1::5432 $(PG_IMAGE) -c max_connections=500 -c fsync=off >/dev/null
	@for i in $$(seq 1 30); do \
	  docker exec $(PG_TEST) pg_isready -U discovery >/dev/null 2>&1 && break; \
	  sleep 1; done
	port=$$(docker port $(PG_TEST) 5432/tcp | head -1 | sed 's/.*://'); \
	  PGHOST=127.0.0.1 PGPORT=$$port PGUSER=discovery PGPASSWORD=test PGDATABASE=discovery \
	  $(PG_SUITE); \
	  status=$$?; docker rm -fv $(PG_TEST) >/dev/null 2>&1; exit $$status
else
	scripts/test-pg.sh run "$(PG_SUITE)"
endif

test-postgres-suite:      ## the whole suite on the Postgres the PG* variables name (CI's)
	$(PG_SUITE)

PG_IMAGE := postgres:16.15-alpine
PG_SUITE = LOCALHARNESS_STORE=postgres uv run --group cluster --group mcp pytest tests/ -q -n $(PYTEST_N) \
  -m 'not slow and not network and not litellm'
# One container per worktree on a docker-assigned port, so parallel worktrees do not kill each other's database. #705.
PG_TEST := lh-pg-test-$(shell printf '%s' '$(CURDIR)' | cksum | cut -d' ' -f1)

lint:                     ## shellcheck every script, syntax-check every one
	shellcheck -S warning scripts/*.sh
	@for f in scripts/*.sh; do bash -n "$$f" || exit 1; done
	uv run python -m harness.privacy
	uv run python -m harness.specs
	@echo "lint ok"

smoke:                    ## end-to-end; REQUIRES the services to be running
	./scripts/smoke.sh

services:                 ## install launchd units so the services survive a reboot
	./scripts/launchd.sh install

evals:                    ## compare candidates; REQUIRES the services running
	uv run python -m evals.run --modality $(MODALITY) \
	  --candidates $(CANDIDATES) --out .logs/evals-$$(date +%Y%m%d-%H%M%S)

MODALITY   ?= all
CANDIDATES ?= mlx-community/Qwen2.5-1.5B-Instruct-4bit

clean:
	rm -f tools/h3probe
	rm -rf .pytest_cache .ruff_cache
	find . -name __pycache__ -not -path './.venv/*' -prune -exec rm -rf {} +
