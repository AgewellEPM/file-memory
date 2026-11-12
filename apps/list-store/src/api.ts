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
  /** A Google sign-in is on file; sessions renew without another sign-in. */
  signedIn: boolean;
  endpoint: string;
  installationId: string;
  model: string | null;
  expiresAt: string | null;
  limits: Limits | null;
  dataPolicy: DataPolicy | null;
  accountProvider: "google" | "access-code" | null;
  accountEmail: string | null;
}

export interface LoginStart {
  url: string;
  nonce: string;
}

/** Event names emitted by the Rust side when a browser sign-in finishes. */
export const EVENT_SESSION = "perslis-session";
export const EVENT_SESSION_ERROR = "perslis-session-error";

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

export interface DayIndex { date: string; count: number }
export interface JournalEvent {
  id: number; occurredAt: string; folderName: string; path: string; action: string; detail: string;
}
export interface JournalNote { id: string; day: string; title: string; body: string; updatedAt: string }
export interface JournalDay {
  date: string; eventTotal: number; recordedItems: number; filesChanged: number;
  foldersScanned: number; events: JournalEvent[]; notes: JournalNote[]; offset: number;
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
  journalDays: (query: string) => invoke<DayIndex[]>("journal_days", { query }),
  journalDay: (date: string, offset = 0) => invoke<JournalDay>("journal_day", { date, offset }),
  saveJournalNote: (id: string | null, date: string, title: string, body: string) =>
    invoke<JournalNote>("save_journal_note", { id, date, title, body }),
  deleteJournalNote: (id: string) => invoke<boolean>("delete_journal_note", { id }),
  exportJournalDay: (date: string) => invoke<boolean>("export_journal_day", { date }),
  library: () => invoke<LibraryView>("library"),
  items: (folder: string | null, query: string, limit: number, offset: number) =>
    invoke<ItemPage>("items", { folder, query: query || null, limit, offset }),
  addFolder: () => invoke<FolderRecord | null>("add_folder"),
  rescanFolder: (id: string) => invoke<FolderRecord>("rescan_folder", { id }),
  removeFolder: (id: string) => invoke<boolean>("remove_folder", { id }),
  perslisStatus: () => invoke<SessionStatus>("perslis_status"),
  connect: (accessCode: string) => invoke<SessionStatus>("connect", { accessCode }),
  beginGoogleLogin: () => invoke<LoginStart>("begin_google_login"),
  completeGoogleLogin: (grant: string, nonce: string) =>
    invoke<SessionStatus>("complete_google_login", { grant, nonce }),
  disconnect: () => invoke<SessionStatus>("disconnect"),
  setEndpoint: (baseUrl: string) => invoke<SessionStatus>("set_endpoint", { baseUrl }),
  ask: (question: string, conversation: Turn[]) =>
    invoke<AskResult>("ask", { question, conversation }),
  desktopAgentStatus: () => invoke<DesktopAgentStatus>("desktop_agent_status"),
  openDesktopAgentPage: () => invoke<void>("open_desktop_agent_page"),
};
