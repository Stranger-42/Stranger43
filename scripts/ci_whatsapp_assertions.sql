-- Execute ONLY after the isolated fixture and intake review draft.
-- All records and roles are synthetic. ON_ERROR_STOP=1 must be enabled.
set role service_role;
do $$
declare
  a jsonb := '{"account_id":"111","phone_number_id":"222","message_id":"wamid.synthetic.1","sender_id":"synthetic-sender","kind":"text","timestamp":1798466400,"text":"عقار تجريبي","media_id":""}'::jsonb;
  b jsonb := '{"account_id":"111","phone_number_id":"222","message_id":"wamid.synthetic.2","sender_id":"synthetic-sender","kind":"audio","timestamp":1798466401,"text":"","media_id":"333"}'::jsonb;
  n integer;
begin
  n:=public.store_whatsapp_intake(jsonb_build_array(a,b));
  if n<>2 then raise exception 'Expected two acknowledgments'; end if;
  n:=public.store_whatsapp_intake(jsonb_build_array(a,b));
  if n<>2 or (select count(*) from public.whatsapp_messages where source_account_id='111')<>2 then
    raise exception 'Replay created duplicates';
  end if;
  if not exists (select 1 from public.whatsapp_messages
      where wa_message_id='wamid.synthetic.2' and source_kind='audio'
      and source_media_id='333' and raw_payload is null and processing_status='received'
      and media_metadata='[{"id":"333","type":"audio"}]'::jsonb) then
    raise exception 'Audio draft storage incorrect';
  end if;
  if not exists (select 1 from public.whatsapp_messages
      where wa_message_id='legacy.synthetic' and source_account_id is null and message_text='legacy row') then
    raise exception 'Legacy row modified';
  end if;

  begin
    perform public.store_whatsapp_intake(jsonb_build_array(
       a || '{"message_id":"wamid.synthetic.rollback"}'::jsonb, a || '{"text":"changed"}'::jsonb));
    raise exception 'Conflicting replay was accepted';
  exception when unique_violation then null; end;
  if exists (select 1 from public.whatsapp_messages where wa_message_id='wamid.synthetic.rollback') then
    raise exception 'Conflicting batch was not rolled back';
  end if;
  if not exists (select 1 from public.whatsapp_messages where wa_message_id='wamid.synthetic.1' and message_text='عقار تجريبي') then
    raise exception 'Conflicting replay overwrote original';
  end if;
  begin
    perform public.store_whatsapp_intake(jsonb_build_array(a || '{"account_id":"999"}'::jsonb));
    raise exception 'Cross-account collision was accepted';
  exception when unique_violation then null; end;
  begin
    perform public.store_whatsapp_intake(jsonb_build_array(a || '{"status":"approved"}'::jsonb));
    raise exception 'Unexpected field accepted';
  exception when invalid_parameter_value then null; end;
  begin
    perform public.store_whatsapp_intake(jsonb_build_array(a || '{"timestamp":"1798466400"}'::jsonb));
    raise exception 'Ill-typed field accepted';
  exception when invalid_parameter_value then null; end;
  begin
    perform public.store_whatsapp_intake(jsonb_build_array(a || jsonb_build_object('sender_id',repeat('x',513))));
    raise exception 'Overlong identifier was accepted';
  exception when invalid_parameter_value then null; end;
  begin
    perform public.store_whatsapp_intake(jsonb_build_array(a || '{"media_id":"555"}'::jsonb));
    raise exception 'Invalid media accepted';
  exception when invalid_parameter_value then null; end;
  begin
    perform public.store_whatsapp_intake(jsonb_build_array(a || '{"message_id":"legacy.synthetic"}'::jsonb));
    raise exception 'Legacy collision was accepted';
  exception when unique_violation then null; end;
end;
$$;
reset role;

set role anon;
do $$
begin
  if has_function_privilege(current_user,'public.store_whatsapp_intake(jsonb)','EXECUTE') then
    raise exception 'Anonymous has intake RPC access';
  end if;
  begin
    perform count(*) from public.whatsapp_messages;
    raise exception 'Anonymous read private messages';
  exception when insufficient_privilege then null; end;
end;
$$;
reset role;

set role authenticated;
select set_config('aqaba.test_admin','false',false);
do $$
begin
  if has_function_privilege(current_user,'public.store_whatsapp_intake(jsonb)','EXECUTE') then
    raise exception 'Authenticated viewer has intake RPC access';
  end if;
  if (select count(*) from public.whatsapp_messages)<>0 then
    raise exception 'Ordinary viewer read private messages';
  end if;
end;
$$;

select set_config('aqaba.test_admin','true',false);
do $$
begin
  if (select count(*) from public.whatsapp_messages)<>3 then
    raise exception 'Admin fixture could not read private inbox';
  end if;
  update public.whatsapp_messages set processing_status='processing' where wa_message_id='wamid.synthetic.1';
  if not found then raise exception 'Admin could not update processing state'; end if;
  begin
    update public.whatsapp_messages set message_text='changed by manager' where wa_message_id='wamid.synthetic.1';
    raise exception 'Original incoming content was mutable';
  exception when check_violation then null; end;
  begin
    update public.whatsapp_messages set source_account_id='111' where wa_message_id='legacy.synthetic';
    raise exception 'Legacy source was spoofed';
  exception when check_violation then null; end;
  begin
    insert into public.whatsapp_messages(wa_message_id,sender_phone,source_account_id,source_phone_number_id,
            source_timestamp,source_kind,source_digest)
        values ('wamid.synthetic.spoof','fake','111','222',1798466400,'text',sha256(convert_to('fake','UTF8')));
    raise exception 'Manager could forge server-intake source';
  exception when insufficient_privilege then null; end;
end;
$$;
reset role;
select 'PASS: PostgreSQL intake persistence, replay, atomicity, and role isolation' as result;
