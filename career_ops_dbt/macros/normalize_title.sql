{#
    Title normalisation for joining / de-duplicating postings.

    What it does: lowercases, drops seniority words, cleans up the punctuation
    they leave behind (". ", "()"), collapses runs of whitespace.

    What it deliberately does NOT do: cut everything after a comma or a dash.
    "Data Engineer, Payments" and "Data Engineer, Fraud" are two different
    roles, and a normaliser that truncates them would merge them into one.
#}
{% macro normalize_title(column_name) %}
    trim(
        regexp_replace(
            regexp_replace(
                regexp_replace(
                    regexp_replace(
                        lower(coalesce({{ column_name }}, '')),
                        '\b(senior|sr\.?|junior|jr\.?|lead|staff|principal|mid-level|mid)\b',
                        '',
                        'g'
                    ),
                    '\(\s*\)',
                    '',
                    'g'
                ),
                '\s+',
                ' ',
                'g'
            ),
            '^[^a-z0-9]+|[^a-z0-9]+$',
            '',
            'g'
        )
    )
{% endmacro %}
