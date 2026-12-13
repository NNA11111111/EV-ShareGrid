ALTER TABLE charging_station DROP CONSTRAINT IF EXISTS chk_station_power_non_negative;
ALTER TABLE charging_station ADD CONSTRAINT chk_station_power_non_negative
    CHECK (station_power_kw >= 0) NOT VALID;

ALTER TABLE grid_cluster DROP CONSTRAINT IF EXISTS chk_cluster_grid_limit_positive;
ALTER TABLE grid_cluster ADD CONSTRAINT chk_cluster_grid_limit_positive
    CHECK (grid_limit_kw > 0) NOT VALID;

ALTER TABLE schedule DROP CONSTRAINT IF EXISTS chk_schedule_slot_aligned;
ALTER TABLE schedule ADD CONSTRAINT chk_schedule_slot_aligned
    CHECK (mod(extract(epoch FROM slot_start), 900) = 0) NOT VALID;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM charging_station WHERE NOT (station_power_kw >= 0)) THEN
        ALTER TABLE charging_station VALIDATE CONSTRAINT chk_station_power_non_negative;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM grid_cluster WHERE NOT (grid_limit_kw > 0)) THEN
        ALTER TABLE grid_cluster VALIDATE CONSTRAINT chk_cluster_grid_limit_positive;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM schedule WHERE NOT (mod(extract(epoch FROM slot_start), 900) = 0)) THEN
        ALTER TABLE schedule VALIDATE CONSTRAINT chk_schedule_slot_aligned;
    END IF;
END $$;
