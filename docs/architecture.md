# Architecture

The system is organized around five layers:

1. Source registry in Postgres
2. Raw evidence retention in blob/local storage
3. Normalized document outputs in blob/local storage
4. Canonical relational model in Postgres
5. Optional retrieval layer later

Center of gravity is Postgres. Raw source evidence is never replaced; new crawls create new artifacts and documents.
