-- Duty Scheduling App: database tables (Supabase Postgres).
--
-- db/setup.py runs this file after `SET search_path TO <schema>`, so names here are unqualified. The app uses the
-- schema "duty"; the tests create and drop a throwaway schema. Every statement is safe to run again.
--
-- Security: these tables live outside Supabase's "public" schema, so Supabase's web API does not serve them, and
-- row-level security is on with no policies, as a second lock. Only the app's server connection reads and writes them.
-- Every table carries team_id (the staff), so more staffs can be added later.

create table if not exists staffs (
    id               text primary key,                 -- e.g. "east-good-counsel", from data/campus.json
    area             text not null,
    name             text not null,
    buildings        text[] not null default '{}',
    staff_size       int check (staff_size > 0),        -- null = not provided yet (the demo uses 8 made-up RAs)
    weekday_coverage int check (weekday_coverage >= 0),
    weekend_coverage int check (weekend_coverage >= 0),
    note             text,
    sort_order       int not null default 0,            -- order in data/campus.json
    demo_fill        boolean not null default false     -- fill missing availability with made-up demo data
);
-- db/setup.py sets demo_fill from data/campus.json (on only for Demo Hall Staff). A staff added any other way, such as
-- a row added by hand, gets it off, so made-up RAs never reach a real staff. A database made when the default was true
-- picks this up the next time setup.py runs; staffs already there keep their setting.
alter table staffs alter column demo_fill set default false;

create table if not exists ras (
    id         bigint generated always as identity primary key,
    team_id    text not null references staffs (id),
    name       text not null,
    active     boolean not null default true,           -- removed RAs are deactivated, never deleted (history)
    user_id    uuid,                                     -- the sign-in account that claimed this name
    created_at timestamptz not null default now(),
    unique (team_id, name),
    unique (id, team_id)
);

create table if not exists months (
    team_id     text not null references staffs (id),
    ym          text not null check (ym ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    target_date date,                                    -- target submission date
    opened_at   timestamptz not null default now(),
    primary key (team_id, ym)
);

create table if not exists availability (
    team_id    text not null,
    ra_id      bigint not null,
    night      date not null,
    mark       char(1) not null check (mark in ('P', 'A', 'U')),
    updated_at timestamptz not null default now(),
    primary key (ra_id, night),
    foreign key (ra_id, team_id) references ras (id, team_id)
);
create index if not exists availability_team_night on availability (team_id, night);

create table if not exists submissions (
    team_id      text not null,
    ym           text not null check (ym ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    ra_id        bigint not null,
    submitted_at timestamptz not null default now(),
    source       text not null check (source in ('ra', 'grd', 'demo')),
    primary key (ra_id, ym),
    foreign key (ra_id, team_id) references ras (id, team_id)
);
create index if not exists submissions_team_ym on submissions (team_id, ym);

-- A published month. Republishing replaces the row; its assignments and balances go with it (on delete cascade).
create table if not exists schedules (
    team_id      text not null references staffs (id),
    ym           text not null check (ym ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    roster       bigint[] not null,                    -- ras.id of the RAs scheduled, in order
    coverage     jsonb not null,                       -- {"2026-11-01": 1, ...} as it was when published
    availability jsonb not null,                       -- {"<ras.id>": {"2026-11-01": "P", ...}} as it was when published
    result       jsonb not null,                       -- uncovered nights, diagnosis and optimizer stages
    carried_from text,                                 -- the month whose balances were carried forward
    published_at timestamptz not null default now(),
    primary key (team_id, ym)
);

create table if not exists assignments (
    team_id text not null,
    ym      text not null,
    night   date not null,
    ra_id   bigint not null,
    primary key (team_id, night, ra_id),
    foreign key (team_id, ym) references schedules (team_id, ym) on delete cascade,
    foreign key (ra_id, team_id) references ras (id, team_id)
);

-- Cumulative balances after a published month: nights worked minus fair share, summed across months.
create table if not exists balances (
    team_id  text not null,
    ym       text not null,
    ra_id    bigint not null,
    category text not null check (category in ('weekday', 'weekend')),
    balance  numeric(10, 4) not null,
    primary key (team_id, ym, ra_id, category),
    foreign key (team_id, ym) references schedules (team_id, ym) on delete cascade,
    foreign key (ra_id, team_id) references ras (id, team_id)
);

alter table staffs       enable row level security;
alter table ras          enable row level security;
alter table months       enable row level security;
alter table availability enable row level security;
alter table submissions  enable row level security;
alter table schedules    enable row level security;
alter table assignments  enable row level security;
alter table balances     enable row level security;

-- ---- Accounts and invite links ----------------------------------------------------------------------------------
-- Passwords are never stored here: Supabase Auth keeps them. user_id is the Supabase Auth user's id.

create table if not exists accounts (
    user_id    uuid primary key,
    email      text not null unique,
    role       text not null check (role in ('admin', 'grd', 'ra')),
    created_at timestamptz not null default now()
);
-- A GRD's own name, entered when they create their account, so the admin can see who each GRD is. (An RA's name is
-- the roster name they claim, in ras.) Null for accounts made before this column existed and for the demo accounts.
alter table accounts add column if not exists display_name text;
do $$
begin
    if not exists (select 1 from pg_constraint where conname = 'accounts_display_name_len'
                   and conrelid = 'accounts'::regclass) then
        alter table accounts add constraint accounts_display_name_len
            check (display_name is null or char_length(display_name) between 1 and 80);
    end if;
end $$;

-- The staffs each GRD runs.
create table if not exists grd_staffs (
    user_id uuid not null references accounts (user_id) on delete cascade,
    team_id text not null references staffs (id),
    primary key (user_id, team_id)
);

-- An RA account claims one roster name; removing the account frees the name again.
create unique index if not exists ras_user_id on ras (user_id) where user_id is not null;

-- The calendar colour an RA picked when they joined (a hex value from the app's palette). Two RAs on one staff can't
-- have the same one; removing an RA or their account clears it.
alter table ras add column if not exists color text;
create unique index if not exists ras_team_color on ras (team_id, color) where color is not null;
do $$
begin
    if not exists (select 1 from pg_constraint where conname = 'ras_user_id_fkey'
                   and conrelid = 'ras'::regclass) then
        alter table ras add constraint ras_user_id_fkey
            foreign key (user_id) references accounts (user_id) on delete set null;
    end if;
end $$;

-- Invite and reset links. Only a SHA-256 hash of the link's token is stored, so the database can't be used to rebuild
-- a working link. kind: 'staff' (the staff's invite link for RAs, 14 days), 'grd' (single use, for one GRD),
-- 'reset' (single use, 24 hours, sets a new password for one RA).
create table if not exists invites (
    id         bigint generated always as identity primary key,
    kind       text not null check (kind in ('staff', 'grd', 'reset')),
    token_hash text not null unique,
    team_id    text references staffs (id),             -- staff invites
    team_ids   text[],                                   -- GRD invites: the staffs the new GRD will run
    user_id    uuid references accounts (user_id) on delete cascade,     -- reset links: whose password
    created_by uuid references accounts (user_id) on delete set null,
    created_at timestamptz not null default now(),
    expires_at timestamptz not null,
    revoked_at timestamptz,
    used_at    timestamptz,
    check (kind <> 'staff' or team_id is not null),
    check (kind <> 'grd' or team_ids is not null),
    check (kind <> 'reset' or user_id is not null)
);
create index if not exists invites_team on invites (team_id, kind);

alter table accounts   enable row level security;
alter table grd_staffs enable row level security;
alter table invites    enable row level security;

-- ---- Fairness starting point ------------------------------------------------------------------------------------
-- Nights each RA worked before a month, entered by the GRD (for example when a staff starts using the app in January,
-- or to correct the running totals). When a month has rows here, they replace carry-forward from the month before:
-- each RA starts at their nights minus the staff average, per category.
create table if not exists starting_counts (
    team_id text not null,
    ym      text not null check (ym ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    ra_id   bigint not null,
    weekday int not null check (weekday between 0 and 500),
    weekend int not null check (weekend between 0 and 500),
    set_at  timestamptz not null default now(),
    primary key (ra_id, ym),
    foreign key (team_id, ym) references months (team_id, ym),
    foreign key (ra_id, team_id) references ras (id, team_id)
);
create index if not exists starting_counts_team_ym on starting_counts (team_id, ym);
-- For a spring month after January: the part of weekday/weekend already worked this semester (the rest is from the
-- fall), so the app can show semester and full-year totals. 0 otherwise; in the fall all of it is this semester's.
alter table starting_counts add column if not exists sem_weekday int not null default 0;
alter table starting_counts add column if not exists sem_weekend int not null default 0;
do $$
begin
    if not exists (select 1 from pg_constraint where conname = 'starting_counts_sem_within_total'
                   and conrelid = 'starting_counts'::regclass) then
        alter table starting_counts add constraint starting_counts_sem_within_total
            check (sem_weekday between 0 and weekday and sem_weekend between 0 and weekend);
    end if;
end $$;
-- No longer used: the app once let the GRD set a separate "current balance" for fairness. It now uses only the nights
-- entered above. The columns stay so databases that already have them need no migration; the app leaves them null.
alter table starting_counts add column if not exists fair_weekday int;
alter table starting_counts add column if not exists fair_weekend int;
do $$
begin
    if not exists (select 1 from pg_constraint where conname = 'starting_counts_fair_range'
                   and conrelid = 'starting_counts'::regclass) then
        alter table starting_counts add constraint starting_counts_fair_range
            check (fair_weekday between 0 and 500 and fair_weekend between 0 and 500);
    end if;
end $$;

alter table starting_counts enable row level security;

-- ---- Replacing an RA ---------------------------------------------------------------------------------------------
-- An RA who took over a leaving RA's spot on the same staff: they inherit that RA's catch-up balances and year-to-date
-- nights. The leaving RA's row stays (inactive), so past calendars keep the name of whoever worked each night.
alter table ras add column if not exists replaces bigint references ras (id);

-- 'claim' links (single use, 14 days) let one new RA join under one roster name, made when a GRD replaces an RA.
alter table invites add column if not exists ra_name text;
alter table invites drop constraint if exists invites_kind_check;
alter table invites add constraint invites_kind_check check (kind in ('staff', 'grd', 'reset', 'claim'));
do $$
begin
    if not exists (select 1 from pg_constraint where conname = 'invites_claim_fields'
                   and conrelid = 'invites'::regclass) then
        alter table invites add constraint invites_claim_fields
            check (kind <> 'claim' or (team_id is not null and ra_name is not null));
    end if;
end $$;
