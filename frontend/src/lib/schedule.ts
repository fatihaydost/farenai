/** Check intervals offered in the UI, in seconds. */
export const SCHEDULE_INTERVAL_PRESETS: readonly number[] = [
  300, 900, 1800, 3600, 10800, 21600, 43200, 86400,
];

/** What a newly approved source starts with; same as the backend default. */
export const DEFAULT_SCHEDULE_INTERVAL_S = 3600;
