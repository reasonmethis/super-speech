import { existsSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";

/**
 * A setting that reaches the engine as an empty file in the runtime folder. The
 * engine checks the file while it runs, so a setting also reaches an engine that
 * the app adopted instead of starting.
 */
export interface EngineSetting {
  file: string;
  /** What the setting is while no file exists, which is also its default */
  withoutFile: boolean;
}

export const MUTE_MICROPHONE: EngineSetting = {
  file: "MUTE_MICROPHONE",
  withoutFile: false,
};
export const WAIT_FOR_QUIET: EngineSetting = {
  file: "WAIT_FOR_QUIET",
  withoutFile: false,
};
export const WAITING_CHIME: EngineSetting = {
  file: "WAITING_CHIME_OFF",
  withoutFile: true,
};

export function readEngineSetting(directory: string, setting: EngineSetting): boolean {
  return existsSync(path.join(directory, setting.file)) !== setting.withoutFile;
}

export function writeEngineSetting(
  directory: string,
  setting: EngineSetting,
  enabled: unknown,
): void {
  if (typeof enabled !== "boolean") {
    throw new Error("Setting must be true or false");
  }
  const file = path.join(directory, setting.file);
  if (enabled !== setting.withoutFile) {
    mkdirSync(directory, { recursive: true });
    writeFileSync(file, "");
  } else {
    rmSync(file, { force: true });
  }
}
