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
