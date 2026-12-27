.PHONY: check check-package check-evidence verify-go-test
CHANGE ?= require-executable-requirement-test-matrices
SWARM_MODULES := test_swarm_integration test_swarm_flow test_swarm_observations test_comparison_receipt \
  test_unittest_observation test_swarm_generations test_swarm_campaign test_swarm_campaign_host \
  test_swarm_campaign_git test_swarm_schedule
check: check-package check-evidence

check-package:
	python3 -B scripts/test_evidence_graph_check.py
	python3 -B scripts/test_portable_policies.py
	python3 -B scripts/test_full_lifecycle.py
	python3 -B scripts/test_specialist_skills.py
	python3 -B scripts/test_audit_sources.py
	python3 -B scripts/test_bootstrap.py
	python3 -B scripts/test_model_review.py
	PYTHONDONTWRITEBYTECODE=1 python3 scripts/local_verify.py workflow-tests --cwd . --scope scripts --output-dir data/checks --timeout 120

check-evidence:
	@mkdir -p data/checks
	python3 -B scripts/requirement_tests.py --root . --change "$(CHANGE)" validate
	python3 -B scripts/discovery_ledger.py --root . --change "$(CHANGE)"
	@evidence_dir=$$(mktemp -d data/checks/requirement-dag.XXXXXX); \
		python3 -B scripts/requirement_tests.py --root . --change "$(CHANGE)" run --all --require-clean --output "$$evidence_dir/result.json" && \
		python3 -B scripts/reuse_suite_evidence.py --root . --change "$(CHANGE)" --evidence "$$evidence_dir/result.json" \
			--run-missing $(foreach module,$(SWARM_MODULES),--module scripts.$(module))

verify-go-test:
	python3 scripts/local_verify.py go-test --cwd . --package "$(VERIFY_PACKAGES)" --test '$(value VERIFY_TEST)' --scope "$(VERIFY_SCOPE)" --output-dir data/checks
