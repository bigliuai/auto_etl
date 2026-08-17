"""Autonomy resolution (§3.3): jobs.autonomy_mode -> input_schemas.autonomy_override
-> app_settings.default_autonomy. First non-null wins; the job stores the RESOLVED
value so later dial changes cannot rewrite history."""
