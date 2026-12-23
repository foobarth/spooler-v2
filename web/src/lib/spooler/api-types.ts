// Hand-written aliases onto the generated OpenAPI types (types.ts). Consumers
// import these names instead of reaching into components["schemas"] directly.
import type { components } from './types';

type Schemas = components['schemas'];

export type ErrorResponse = Schemas['ErrorResponse'];
export type ExternalIndex = Schemas['ExternalIndex'];
export type ExternalHistoryItem = Schemas['ExternalHistoryItem'];
export type ExternalHistoryList = Schemas['ExternalHistoryList'];
export type ExternalStats = Schemas['ExternalStats'];
export type ExternalPrinter = Schemas['ExternalPrinter'];
export type ExternalPrinters = Schemas['ExternalPrinters'];
export type ExternalRequestView = Schemas['ExternalRequestView'];
export type ExternalRequestCreated = Schemas['ExternalRequestCreated'];
export type ExternalRequestFileResponse = Schemas['ExternalRequestFileResponse'];
export type ReferenceUpdateResponse = Schemas['ReferenceUpdateResponse'];
export type OctoPrintVersion = Schemas['OctoPrintVersion'];
export type OctoPrintUploadResponse = Schemas['OctoPrintUploadResponse'];
export type MoonrakerServerInfoResponse = Schemas['MoonrakerServerInfoResponse'];
export type MoonrakerLaneDataResponse = Schemas['MoonrakerLaneDataResponse'];
export type MoonrakerUploadResponse = Schemas['MoonrakerUploadResponse'];
export type MoonrakerStartResponse = Schemas['MoonrakerStartResponse'];

// UI REST: printers/control/camera (#184 slice 4 group 1).
export type Printer = Schemas['Printer'];
export type PrinterTypeInfo = Schemas['PrinterTypeInfo'];
export type ControlLogEntry = Schemas['ControlLogEntry'];
export type IdleGuardStatus = Schemas['IdleGuardStatus'];
export type UploadResponse = Schemas['UploadResponse'];
export type TraySpool = Schemas['TraySpool'];
export type CanvasTray = Schemas['CanvasTray'];
export type GcodeEvent = Schemas['GcodeEvent'];
export type Reason = Schemas['Reason'];

// UI REST: queue, planned starts and print requests (#184 slice 4 group 2).
export type QueueJob = Schemas['QueueJob'];
export type QueueList = Schemas['QueueList'];
export type QueueJobResponse = Schemas['QueueJobResponse'];
export type QueuePrintInfo = Schemas['QueuePrintInfo'];
export type QueueColorTool = Schemas['QueueColorTool'];
export type QuietHoursSummary = Schemas['QuietHoursSummary'];
export type PlannedResponse = Schemas['PlannedResponse'];
export type OkResponse = Schemas['OkResponse'];
export type PrintRequest = Schemas['PrintRequest'];
export type PrintRequestFile = Schemas['PrintRequestFile'];
export type PrintRequestJob = Schemas['PrintRequestJob'];
export type PrintRequestEstimate = Schemas['PrintRequestEstimate'];
export type PrintRequestHistoryEntry = Schemas['PrintRequestHistoryEntry'];
export type PrintRequestList = Schemas['PrintRequestList'];
export type PrintRequestResponse = Schemas['PrintRequestResponse'];

// UI REST: history, stats, ledger and Spoolman (#184 slice 4 group 3).
export type HistoryEntry = Schemas['HistoryEntry'];
export type HistoryPause = Schemas['HistoryPause'];
export type HistorySpool = Schemas['HistorySpool'];
export type HistoryStats = Schemas['HistoryStats'];
export type HistoryStatsResults = Schemas['HistoryStatsResults'];
export type HistoryStatsPrinter = Schemas['HistoryStatsPrinter'];
export type HistoryStatsSeriesPoint = Schemas['HistoryStatsSeriesPoint'];
export type HistoryEstimates = Schemas['HistoryEstimates'];
export type HistoryEstimateFile = Schemas['HistoryEstimateFile'];
export type LedgerItem = Schemas['LedgerItem'];
export type LedgerSummary = Schemas['LedgerSummary'];
export type LedgerList = Schemas['LedgerList'];
export type FilamentMeta = Schemas['FilamentMeta'];
export type FilamentMaterial = Schemas['FilamentMaterial'];
export type SpoolmanDbFilament = Schemas['SpoolmanDbFilament'];
export type ImportFilamentsResponse = Schemas['ImportFilamentsResponse'];
