# Portfolio

Analytics / data-engineering work. Each folder has its own README.

## Active projects

| Project | What it is | Stack |
|---------|------------|-------|
| [career_ops_dbt](career_ops_dbt/) | dbt + DuckDB star schema over the plain-text files of my job-search pipeline: `source()` over TSVs, staging → intermediate → marts (`dim_company`, `fct_jobs_incremental`, `fct_funnel_daily`, `fct_job_reposts`), SCD2 snapshot over application status, dbt unit tests, sqlfluff, CI on every push | dbt, DuckDB, SQL, uv |
| [history-rag](history-rag/) | Local RAG knowledge assistant: assessment knowledge base with per-year criteria, ADR-tracked design, unverified records kept out of the output | Python, LLM |
| [English-tutor](English-tutor/) | Telegram tutor bot: voice input (Groq Whisper), LLM-generated lessons cached in SQLite, SRS vocabulary review, spaced reminders | Python, SQLite, Telegram Bot API |

## Competitions and notebooks

| Project | What it is |
|---------|------------|
| [turnstile-competition](turnstile-competition/) | ODS autumn 2025 classic-models track |
| [50-startups-regression](50-startups-regression/) | Linear regression vs gradient boosting with EDA and preprocessing |
| [portuguese-wine-quality-classification](portuguese-wine-quality-classification/) | Logistic regression (tuned), decision tree, KNN, random forest, gradient boosting and ensembles |
| [energy-consumption-forecasting](energy-consumption-forecasting/) | Forecasting electricity consumption (AEP_MW) from a time series |
| [bankruptcy-prediction](bankruptcy-prediction/) | Company bankruptcy prediction with feature selection |

