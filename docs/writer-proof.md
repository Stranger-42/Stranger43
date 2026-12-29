# Disposable text writer

Only the isolated inbox CI job consumes the writer template. Its synthetic
fixture and explicit transaction guard are required. It moves the existing
RPC inside that test transaction and rolls back on Supabase. Do not apply it
to an existing database. The normal bootstrap and webhook remain unchanged.

The same job also creates a separate temporary PostgreSQL cluster with
minimal auth/storage stubs, TCP loopback only and fresh SCRAM credentials.
Only that cluster enables writer LOGIN. The owner stays NOLOGIN. Two separate
sessions submit one synthetic message. Wrong passwords, direct table access
and switching roles must fail. No hosted connection or TLS handshake is tested.

The offline endpoint check requires both reviewed staging lists, exact direct
host and verify-full. Both lists ship empty. Before any live adapter, require
a trusted CA, isolated libpq configuration without inherited overrides, server
credential rotation, verified account/phone scope and a reviewed migration.
No production, external installer or transport is enabled by this package.
