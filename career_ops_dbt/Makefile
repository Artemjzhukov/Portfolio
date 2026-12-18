.PHONY: sync build unit lint docs clean

# Re-export the TSV inputs from a local career-ops checkout (anonymised).
CAREER_OPS_DATA ?= ../../career-ops/data

sync:
	uv run python scripts/export_data.py --source $(CAREER_OPS_DATA) --out data

build:
	uv run dbt deps
	uv run dbt build --profiles-dir .

unit:
	uv run dbt test --select test_type:unit --profiles-dir .

lint:
	uv run dbt compile --profiles-dir .
	uv run sqlfluff lint models macros snapshots

docs:
	uv run dbt docs generate --profiles-dir .
	uv run dbt docs serve --profiles-dir . --port 8081

clean:
	uv run dbt clean
