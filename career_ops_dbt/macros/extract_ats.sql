{#
    Which applicant-tracking system hosts this posting, read off the URL.

    Kept deliberately small: the vendors this pipeline actually meets, and
    'other' for everything else (company career pages, job boards, feeds).
#}
{% macro extract_ats(url_col) %}
    case
        when lower({{ url_col }}) like '%greenhouse.io%'    then 'greenhouse'
        when lower({{ url_col }}) like '%lever.co%'         then 'lever'
        when lower({{ url_col }}) like '%ashbyhq.com%'      then 'ashby'
        when lower({{ url_col }}) like '%workdayjobs.com%'  then 'workday'
        when lower({{ url_col }}) like '%recruitee.com%'    then 'recruitee'
        when lower({{ url_col }}) like '%workable.com%'     then 'workable'
        when lower({{ url_col }}) like '%bamboohr.com%'     then 'bamboohr'
        when lower({{ url_col }}) like '%icims.com%'        then 'icims'
        else 'other'
    end
{% endmacro %}
