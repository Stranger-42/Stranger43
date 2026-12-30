do $guard$
declare r text;
begin
 foreach r in array array['lab_manager','lab_bridge'] loop
 if exists(select from pg_roles where rolname=r and (rolcanlogin or rolbypassrls or rolsuper or rolinherit or rolcreaterole or rolcreatedb or rolreplication))
 then raise exception 'API drift role %',r; end if;
 if exists(select from pg_auth_members where member=to_regrole(r) or
   (roleid=to_regrole(r) and not (member='postgres'::regrole and admin_option and not set_option and not inherit_option)
    and not (r='lab_manager' and member='authenticator'::regrole and set_option and not inherit_option and not admin_option)))
 then raise exception 'API drift membership %',r; end if;
 if exists(select from pg_namespace where nspname in ('private','aq_api','aq_gate','aq_intake','lab_bind','lab_review','public')
   and (has_schema_privilege(r,oid,'create') or (nspname<>'public' and has_schema_privilege(r,oid,'usage')
   and not (r='lab_bridge' and nspname in ('private','lab_bind')) and nspname<>'lab_review')))
 then raise exception 'API drift schema %',r; end if;
 if exists(select from pg_proc p join pg_namespace n on n.oid=p.pronamespace
   where nspname in ('public','private','aq_api','aq_gate','aq_intake','lab_bind','lab_review')
   and p.oid<>'lab_review.review_text(uuid,boolean)'::regprocedure and has_function_privilege(r,p.oid,'execute'))
 then raise exception 'API drift routine %',r; end if;
 if exists(select from pg_class c join pg_namespace n on n.oid=c.relnamespace
   join pg_attribute a on a.attrelid=c.oid and a.attnum>0 and not a.attisdropped
   where nspname in ('public','private','aq_api','aq_gate','aq_intake','lab_bind','lab_review')
   and relkind in ('r','p','m','v','f') and (
   has_table_privilege(r,c.oid,'delete,trigger,truncate')
   or has_column_privilege(r,c.oid,a.attnum,'update,references')
   or has_column_privilege(r,c.oid,a.attnum,'insert') and not
    (r='lab_bridge' and c.oid='private.lab_pending'::regclass and attname in ('source','consent_by'))
   or has_column_privilege(r,c.oid,a.attnum,'select') and not (r='lab_bridge' and (
    c.oid='private.whatsapp_messages'::regclass and attname in ('id','source_kind','processing_status','source_account_id','source_phone_number_id')
    or c.oid='private.lab_pending'::regclass and attname in ('draft','source','status')
    or c.oid='lab_bind.manager'::regclass and attname='uid'))))
 then raise exception 'API drift relation %',r; end if;
 if exists(select from pg_proc p,aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
   where p.oid='lab_review.review_text(uuid,boolean)'::regprocedure and
    (not prosecdef or proowner<>'lab_bridge'::regrole or a.grantee not in ('lab_manager'::regrole,'lab_bridge'::regrole)))
 then raise exception 'API drift'; end if;
 end loop;
end $guard$;
