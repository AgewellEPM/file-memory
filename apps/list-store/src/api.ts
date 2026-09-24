// Typed wrappers over the Rust commands. Every shape here mirrors a serde
// struct in src-tauri/src/lib.rs; the contract types mirror
// crates/list-contracts/src/perslis_ai.rs.
import { invoke } from "@tauri-apps/api/core";

export type CatalogKind =
  | "document" | "image" | "video" | "audio" | "archive" | "code" | "data"
  | "spreadsheet" | "presentation" | "folder" | "other";

export interface FolderRecord {
  id: string;
  name: string;
  path: string;
  itemCount: number;
  totalSeen: number;
  truncated: boolean;
  scannedAt: string;
  /** A security-scoped bookmark keeps access to this folder across launches. */
  hasBookmark: boolean;
}

export interface ItemRecord {
  folder: string;
  path: string;
  kind: CatalogKind;
  sizeBytes: number;
  modifiedAt: string;
}

export interface LibraryView {
  folders: FolderRecord[];
  itemTotal: number;
  dataDir: string;
}

export interface ItemPage {
  items: ItemRecord[];
  total: number;
  limit: number;
  offset: number;
}

export interface Limits {
  maxQuestionCharacters: number;
  maxCatalogItems: number;
  maxConversationTurns: number;
  maxAnswerTokens: number;
}

export interface DataPolicy {
  provider: string;
  storedByPerslis: boolean;
  usedForTraining: boolean;
  providerRetentionDays: number;
}

export interface SessionStatus {
  connected: boolean;
  hasAccessCode: boolean;
  endpoint: string;
  installationId: string;
  model: string | null;
  expiresAt: string | null;
  limits: Limits | null;
  dataPolicy: DataPolicy | null;
}

export interface Turn {
  role: "user" | "assistant";
  text: string;
}

export interface Reference {
  folder: string;
  path: string;
}

export interface Usage {
  inputTokens: number;
  outputTokens: number;
  cacheReadInputTokens: number;
  cacheCreationInputTokens: number;
}

export interface AskResult {
  answer: string;
  model: string;
  references: Reference[];
  usage: Usage;
  warnings: string[];
}

export interface DesktopAgentStatus {
  reachable: boolean;
  detail: string;
  downloadUrl: string;
}

export interface CommandError {
  code: string;
  message: string;
  retryable: boolean;
}

export function isCommandError(value: unknown): value is CommandError {
  return typeof value === "object" && value !== null
    && typeof (value as CommandError).code === "string"
    && typeof (value as CommandError).message === "string";
}

export function describeError(error: unknown): string {
  if (isCommandError(error)) return error.message;
  if (error instanceof Error) return error.message;
  return String(error);
}

export const api = {
  library: () => invoke<LibraryView>("library"),
  items: (folder: string | null, query: string, limit: number, offset: number) =>
    invoke<ItemPage>("items", { folder, query: query || null, limit, offset }),
  addFolder: () => invoke<FolderRecord | null>("add_folder"),
  rescanFolder: (id: string) => invoke<FolderRecord>("rescan_folder", { id }),
  removeFolder: (id: string) => invoke<boolean>("remove_folder", { id }),
  perslisStatus: () => invoke<SessionStatus>("perslis_status"),
  connect: (accessCode: string) => invoke<SessionStatus>("connect", { accessCode }),
  disconnect: () => invoke<SessionStatus>("disconnect"),
  setEndpoint: (baseUrl: string) => invoke<SessionStatus>("set_endpoint", { baseUrl }),
  ask: (question: string, conversation: Turn[]) =>
    invoke<AskResult>("ask", { question, conversation }),
  desktopAgentStatus: () => invoke<DesktopAgentStatus>("desktop_agent_status"),
  openDesktopAgentPage: () => invoke<void>("open_desktop_agent_page"),
};
