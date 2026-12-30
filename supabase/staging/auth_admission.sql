do $check$
declare r text;
begin
 foreach r in array array['authenticated','anon','service_role','aq_text_writer'] loop
  if has_any_column_privilege(r,'private.whatsapp_messages','select,insert,update,references')
  or has_table_privilege(r,'private.whatsapp_messages','delete,trigger,truncate')
  or has_schema_privilege(r,'private','usage')
  or has_schema_privilege(r,'aq_api','create')
  or (r <> 'aq_text_writer' and (has_schema_privilege(r,'aq_intake','usage') or has_function_privilege(r,'aq_intake.store_whatsapp_intake(jsonb)','execute')))
  or (r in ('anon','service_role') and has_function_privilege(r,'aq_api.accept_text(jsonb)','execute'))
  then raise exception 'ACL drift'; end if;
 end loop;
 if not exists(select from pg_class where oid='aq_gate.allowed'::regclass
    and relrowsecurity and relforcerowsecurity and relowner<>'aq_text_writer'::regrole)
 or not has_function_privilege('aq_text_writer','auth.uid()','execute')
 or (select count(*) from pg_policy where polrelid='aq_gate.allowed'::regclass)<>1
 or not exists(select from pg_policy where polrelid='aq_gate.allowed'::regclass
    and polname='own_binding' and polcmd='r' and polroles=array['aq_text_writer'::regrole::oid]
    and pg_get_expr(polqual,polrelid)='(uid = auth.uid())')
 or exists(select from pg_roles where rolname='aq_text_writer' and (rolcanlogin or rolbypassrls or rolsuper or rolinherit or rolcreaterole or rolcreatedb))
 or exists(select from pg_auth_members where member in ('aq_text_writer'::regrole,'authenticated'::regrole)
   or (roleid='aq_text_writer'::regrole and (set_option or inherit_option)))
 or exists(select from pg_policies where schemaname in ('storage','realtime','auth'))
 or exists(select from pg_publication_tables where pubname='supabase_realtime')
 or exists(select from storage.buckets)
 or exists(select from pg_trigger where tgrelid='auth.users'::regclass and not tgisinternal)
 or exists(select from pg_proc p,aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
   where p.oid='aq_api.accept_text(jsonb)'::regprocedure and a.grantee not in ('authenticated'::regrole,'aq_text_writer'::regrole))
 or not exists(select from pg_proc where oid='aq_api.accept_text(jsonb)'::regprocedure and prosecdef and proowner='aq_text_writer'::regrole and proconfig @> array['search_path=pg_catalog, pg_temp'])
 or exists(select from pg_class c join pg_namespace n on n.oid=c.relnamespace
   where n.nspname in ('public','aq_api','private','aq_gate','aq_intake') and c.relkind in ('r','p','m','v','f')
   and (has_any_column_privilege('authenticated',c.oid,'select,insert,update,references') or has_table_privilege('authenticated',c.oid,'delete,truncate,trigger')))
 or exists(select from pg_proc p join pg_namespace n on n.oid=p.pronamespace
   where n.nspname in ('public','aq_api','private','aq_gate','aq_intake') and p.oid<>'aq_api.accept_text(jsonb)'::regprocedure
   and has_function_privilege('authenticated',p.oid,'execute'))
 then raise exception 'API drift'; end if;
end $check$;
