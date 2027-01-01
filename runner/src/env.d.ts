declare const process: {
  argv: string[];
  execPath: string;
  exitCode?: number | undefined;
  on(event: string, listener: () => void): void;
  removeListener(event: string, listener: () => void): void;
  cwd(): string;
  stdin: { setEncoding(enc: "utf8"): void } & AsyncIterable<string | Buffer>;
  stdout: { write(data: string): unknown };
  env: Record<string, string | undefined>;
};
declare const Buffer: {
  byteLength(str: string, enc?: "utf8"): number;
};
interface ImportMeta { url: string; }

declare module "node:test" {
  const test: any;
  export = test;
}
declare module "node:assert/strict" {
  const assert: any;
  export = assert;
}
declare module "node:child_process" {
  export function spawnSync(cmd: string, args: string[], opts: any): any;
  export function spawn(cmd: string, args: string[], opts: any): any;
}
