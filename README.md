# Portfolio

Analytics-engineering and data-science work. Each folder has its own README.

## Flagship projects

| Project | What it is | Stack |
|---------|------------|-------|
| **[agentic-analytics-pipeline](https://github.com/Artemjzhukov/agentic-analytics-pipeline)** | The orchestration layer the warehouse reads from, built by directing an AI agent: five small Node tools over plain text (round dashboard, review queue, single-file notes editor, JD fetch + digest), a two-layer data contract, one validated writer per file, and an ATS scanner that sweeps 707 company boards and 22 job boards at zero model tokens | Node.js, Playwright, YAML, Markdown |
| **[career_ops_dbt](career_ops_dbt/)** | Analytics warehouse on top of the plain-text pipeline in [agentic-analytics-pipeline](https://github.com/Artemjzhukov/agentic-analytics-pipeline): `source()` over TSVs → staging → intermediate → marts (`dim_company`, `fct_jobs_incremental`, `fct_funnel_daily`, `fct_job_reposts`), an SCD2 snapshot of application status, dbt unit tests on the join/keying logic, sqlfluff, and CI on every push. 385 postings, 233 companies; URLs and names anonymised so the whole warehouse can be public | dbt, DuckDB, SQL, Python, uv |
| **[history-rag](history-rag/)** | Local RAG knowledge assistant: an assessment knowledge base with per-year criteria, ADR-tracked design decisions, and unverified records kept out of the answer | Python, LLM |
| **[English-tutor](English-tutor/)** | Telegram tutor bot: voice input, LLM-generated lessons cached in SQLite, SRS vocabulary review, spaced reminders | Python, SQLite, Telegram Bot API |

## Notebooks

| Project | What it is |
|---------|------------|
| [50-startups-regression](50-startups-regression/) | Linear regression vs gradient boosting with EDA and preprocessing |
| [portuguese-wine-quality-classification](portuguese-wine-quality-classification/) | Class-imbalance study: logistic regression, decision tree, KNN, random forest, gradient boosting and ensembles |
| [energy-consumption-forecasting](energy-consumption-forecasting/) | Forecasting electricity consumption (AEP_MW) from a time series |
| [bankruptcy-prediction](bankruptcy-prediction/) | Company bankruptcy prediction with feature selection |

