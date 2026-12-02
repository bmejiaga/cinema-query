\copy title FROM 'csv/title.csv' WITH (FORMAT csv, HEADER true)

\copy genre FROM 'csv/genre.csv' WITH (FORMAT csv, HEADER true)

\copy title_genre FROM 'csv/title_genre.csv' WITH (FORMAT csv, HEADER true)

\copy people FROM 'csv/people.csv' WITH (FORMAT csv, HEADER true)

\copy credits (title_id, person_id, role_type, role_detail) FROM 'csv/credits.csv' WITH (FORMAT csv, HEADER true)
