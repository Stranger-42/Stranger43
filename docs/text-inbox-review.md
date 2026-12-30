# Text inbox staging review only

No hosted runner, approved refs or credentials ship here. Never paste the template,
CI scripts, previous bootstrap or reset into a hosted editor. The draft cannot
run unchanged. Only the disposable test can currently render it.

Before a separately approved migration:

1. From the authenticated dashboard confirm the testing organization, staging name,
   healthy status and exact private project ref against the approved change record.
   Use a project-scoped read-only connector or the project's SQL Editor for metadata
   inspection only. Never copy a dashboard password. Check schema inventory, grants,
   extensions, migration history and a usable restore point. Stop concurrent DDL.
   The SQL guard checks the known application baseline, not arbitrary vendor data.
2. Review the exact artifact digest and change window. A future trusted installer
   must pin the approved ref outside Git, derive its direct database hostname,
   check TLS verify-full and server identity before supplying the target assertion.
   PostgreSQL database name alone cannot establish project identity. No arbitrary SQL
   interpolation. Require two distinct reviewed positive decimal strings (1–128 digits)
   from the test business account and phone ID, never webhook input. Keep the rendered
   artifact private. Policy constants may be visible in database catalogs.
3. One transaction adds private.whatsapp_messages, its keys, immutable source trigger,
   text-only checks and scoped RLS. aq_intake.store_whatsapp_intake(jsonb) returns
   an integer after exact replay checks. Its NOLOGIN owner has digest/key read and
   restricted insert. The NOLOGIN writer gets schema usage and RPC execute only.
   No bucket, public API, manager, publication, network or login is provisioned.
   The existing adapter pins a different schema. Do not enable it or fall back to
   service credentials. Review role membership, effective PUBLIC grants, hosted
   postgres role administration and source restrictions before any separate activation.
4. On failure roll back the transaction. On uncertain commit inspect objects first.
   After commit keep both roles locked, revoke writer execute and disconnect callers
   if activated later. Preserve data. For a verified empty inbox only, separately
   approve removing the RPC, trigger, policies, table, helper, empty schemas and roles
   in dependency order without CASCADE. Otherwise restore into an isolated target
   and reconcile messages before switching. No automatic down migration.
