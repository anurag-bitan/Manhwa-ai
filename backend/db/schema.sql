-- Manhwa AI database schema (plain PostgreSQL: local Docker or Neon).
-- Safe to run more than once.

create table if not exists public.processing_jobs (
    id uuid primary key,
    owner_uid text not null,               -- Firebase Auth UID of the uploader
    status text not null default 'UPLOAD_PENDING',
    pdf_storage_path text not null,
    state_json jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now(),
    started_at timestamptz
);

create index if not exists processing_jobs_owner_idx
    on public.processing_jobs (owner_uid);

create index if not exists processing_jobs_status_idx
    on public.processing_jobs (status);

create index if not exists processing_jobs_started_at_idx
    on public.processing_jobs (started_at)
    where started_at is not null;

create index if not exists processing_jobs_owner_started_at_idx
    on public.processing_jobs (owner_uid, started_at)
    where started_at is not null;


-- Reserve a new upload slot. Returns CREATED, PENDING_LIMIT or GLOBAL_PENDING_LIMIT.
create or replace function public.create_processing_upload(
    p_job_id uuid,
    p_owner_uid text,
    p_pdf_storage_path text,
    p_state_json jsonb,
    p_max_pending_uploads integer,
    p_max_pending_uploads_global integer
)
returns text
language plpgsql
as $$
declare
    v_count bigint;
begin
    perform pg_advisory_xact_lock(731020260817);

    select count(*)
      into v_count
      from public.processing_jobs
     where owner_uid = p_owner_uid
       and status = 'UPLOAD_PENDING'
       and created_at >= now() - interval '2 hours';

    if v_count >= greatest(p_max_pending_uploads, 1) then
        return 'PENDING_LIMIT';
    end if;

    select count(*)
      into v_count
      from public.processing_jobs
     where status = 'UPLOAD_PENDING'
       and created_at >= now() - interval '2 hours';

    if v_count >= greatest(p_max_pending_uploads_global, 1) then
        return 'GLOBAL_PENDING_LIMIT';
    end if;

    insert into public.processing_jobs (
        id, status, pdf_storage_path, owner_uid, state_json
    ) values (
        p_job_id, 'UPLOAD_PENDING', p_pdf_storage_path, p_owner_uid, p_state_json
    );

    return 'CREATED';
end;
$$;


-- Move an uploaded job to QUEUED if quotas allow. Returns QUEUED, BUSY,
-- USER_LIMIT, GLOBAL_LIMIT, NOT_FOUND, INVALID_STATUS or ALREADY_<status>.
create or replace function public.queue_processing_job(
    p_job_id uuid,
    p_owner_uid text,
    p_max_user_starts_30d integer,
    p_max_global_starts_30d integer
)
returns text
language plpgsql
as $$
declare
    v_status text;
    v_count bigint;
begin
    -- Serialize launch reservations so simultaneous requests cannot bypass the
    -- global concurrency or rolling quota checks.
    perform pg_advisory_xact_lock(731020260816);

    select status
      into v_status
      from public.processing_jobs
     where id = p_job_id
       and owner_uid = p_owner_uid
     for update;

    if not found then
        return 'NOT_FOUND';
    end if;

    if v_status in ('QUEUED', 'PROCESSING', 'TTS_COMPLETED') then
        return 'ALREADY_' || v_status;
    end if;

    if v_status <> 'UPLOAD_PENDING' then
        return 'INVALID_STATUS';
    end if;

    if exists (
        select 1
          from public.processing_jobs
         where status in ('QUEUED', 'PROCESSING')
           and id <> p_job_id
           -- A job stuck longer than the 2-hour job timeout (e.g. the worker
           -- was killed) no longer blocks everyone else.
           and started_at >= now() - interval '3 hours'
    ) then
        return 'BUSY';
    end if;

    select count(*)
      into v_count
      from public.processing_jobs
     where owner_uid = p_owner_uid
       and started_at >= now() - interval '30 days';
    if v_count >= greatest(p_max_user_starts_30d, 1) then
        return 'USER_LIMIT';
    end if;

    select count(*)
      into v_count
      from public.processing_jobs
     where started_at >= now() - interval '30 days';
    if v_count >= greatest(p_max_global_starts_30d, 1) then
        return 'GLOBAL_LIMIT';
    end if;

    update public.processing_jobs
       set status = 'QUEUED', started_at = now()
     where id = p_job_id;

    return 'QUEUED';
end;
$$;
