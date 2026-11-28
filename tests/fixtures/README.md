# Test fixtures

Recorded API responses used with `respx`, so tests never touch the network.

- `openlibrary_*.json`: real responses from
  `https://openlibrary.org/api/books?bibkeys=ISBN:<isbn>&format=json&jscmd=data` (Nov 2026).
- `googlebooks_9780141036144.json`: written by hand in the documented
  `volumes?q=isbn:` format (Google Books rate-limited anonymous requests when recording).
