-- drop tables if they exist
DROP TABLE IF EXISTS credits;
DROP TABLE IF EXISTS title_genre;
DROP TABLE IF EXISTS genre;
DROP TABLE IF EXISTS people;
DROP TABLE IF EXISTS title;

-- title entity set
CREATE TABLE title (
    title_id          INTEGER       PRIMARY KEY,
    title             VARCHAR(255)  NOT NULL,
    search_category   VARCHAR(20)   NOT NULL
        CHECK (search_category IN ('popular', 'top_rated', 'trending')),
    media_type        VARCHAR(10)   NOT NULL
        CHECK (media_type IN ('movie', 'tv')),
    original_language CHAR(2),
    release_date      DATE,
    release_year      SMALLINT,
    popularity        NUMERIC(10, 4),
    vote_average      NUMERIC(5, 3) CHECK (vote_average BETWEEN 0 AND 10),
    vote_count        INTEGER       CHECK (vote_count >= 0),
    origin_country    VARCHAR(50),
    overview          TEXT,
    is_recent         BOOLEAN       NOT NULL
);

-- genre entity set
CREATE TABLE genre (
    genre_id   INTEGER      PRIMARY KEY,
    genre_name VARCHAR(50)  NOT NULL UNIQUE
);

-- title_genre relationship set
CREATE TABLE title_genre (
    title_id INTEGER NOT NULL REFERENCES title (title_id) ON DELETE CASCADE,
    genre_id INTEGER NOT NULL REFERENCES genre (genre_id) ON DELETE CASCADE,
    PRIMARY KEY (title_id, genre_id)
);

-- people entity set
CREATE TABLE people (
    person_id INTEGER       PRIMARY KEY,
    name      VARCHAR(255)  NOT NULL
);

-- credits relationship set
CREATE TABLE credits (
    credit_id   SERIAL        PRIMARY KEY,
    title_id    INTEGER       NOT NULL REFERENCES title (title_id) ON DELETE CASCADE,
    person_id   INTEGER       NOT NULL REFERENCES people (person_id) ON DELETE CASCADE,
    role_type   VARCHAR(10)   NOT NULL CHECK (role_type IN ('cast', 'crew')),
    role_detail VARCHAR(255)
);
