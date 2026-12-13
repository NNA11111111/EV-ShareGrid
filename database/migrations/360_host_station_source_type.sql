UPDATE charging_station
SET source_type = 'REAL', source_ref = 'HOST_SELF_DECLARED'
WHERE source_type = 'SURVEY'
  AND source_ref IS NULL
  AND osm_id IS NULL
  AND owner_id IS NOT NULL
  AND field_sources = '{"coordinates": "NHA_VAN_HANH", "open_hours": "NHA_VAN_HANH",
                        "station_power_kw": "NHA_VAN_HANH", "service_fee_vnd": "NHA_VAN_HANH"}'::jsonb;
