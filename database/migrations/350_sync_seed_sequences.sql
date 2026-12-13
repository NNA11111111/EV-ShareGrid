DO $$
DECLARE
    col RECORD;
    seq TEXT;
    max_id BIGINT;
    last_id BIGINT;
BEGIN
    FOR col IN
        SELECT c.table_name, c.column_name
        FROM information_schema.columns c
        WHERE c.table_schema = 'public'
          AND c.column_default LIKE 'nextval(%'
    LOOP
        seq := pg_get_serial_sequence(format('public.%I', col.table_name), col.column_name);
        CONTINUE WHEN seq IS NULL;
        EXECUTE format('SELECT max(%I) FROM public.%I', col.column_name, col.table_name) INTO max_id;
        CONTINUE WHEN max_id IS NULL;
        last_id := pg_sequence_last_value(seq::regclass);
        IF last_id IS NULL OR last_id < max_id THEN
            PERFORM setval(seq, max_id, true);
        END IF;
    END LOOP;
END
$$;
