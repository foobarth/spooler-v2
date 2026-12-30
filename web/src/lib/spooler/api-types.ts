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

// UI REST: account, settings, plugins, service, backups, diagnostics, users
// and forensics (#184 slice 4 group 4).
export type FeatureInfo = Schemas['FeatureInfo'];
export type Feature = FeatureInfo;
export type OnboardingStatus = Schemas['OnboardingStatus'];
export type OnboardingSteps = Schemas['OnboardingSteps'];
export type MeProfile = Schemas['MeProfile'];
export type MeStats = Schemas['MeStats'];
export type MeDevice = Schemas['MeDevice'];
export type UserInfo = Schemas['UserInfo'];
export type RoleInfo = Schemas['RoleInfo'];
export type RolePermission = Schemas['RolePermission'];
export type ApiKeyInfo = Schemas['ApiKeyInfo'];
export type NotificationSettings = Schemas['NotificationSettings'];
export type MyNotifications = Schemas['MyNotifications'];
export type PluginView = Schemas['PluginView'];
export type PluginSettingsField = Schemas['PluginSettingsField'];
export type PluginNotify = Schemas['PluginNotify'];
export type PluginNotifyTemplate = Schemas['PluginNotifyTemplate'];
export type PluginNotifyView = Schemas['PluginNotifyView'];
export type RefusedPlugin = Schemas['RefusedPlugin'];
export type PluginInstallPreview = Schemas['PluginInstallPreview'];
export type PluginInstallManifest = Schemas['PluginInstallManifest'];
export type PluginInstallUIEntry = Schemas['PluginInstallUIEntry'];
export type PluginInstallActivation = Schemas['PluginInstallActivation'];
export type PluginInstallAsks = Schemas['PluginInstallAsks'];
export type PluginInstallUnsupported = Schemas['PluginInstallUnsupported'];
export type PluginUIItem = Schemas['PluginUIItem'];
export type PluginUIComponent = Schemas['PluginUIComponent'];
export type PluginUISnapshot = Schemas['PluginUISnapshot'];
export type IntegrationField = Schemas['IntegrationField'];
export type IntegrationTestResult = Schemas['IntegrationTestResult'];
export type IntegrationsResponse = Schemas['IntegrationsResponse'];
export type UpdateStatusResponse = Schemas['UpdateStatusResponse'];
export type ServiceBook = Schemas['ServiceBook'];
export type ServiceTask = Schemas['ServiceTask'];
export type ServiceTaskCreated = Schemas['ServiceTaskCreated'];
export type ServiceLogEntry = Schemas['ServiceLogEntry'];
export type ServiceErrorEntry = Schemas['ServiceErrorEntry'];
export type ServiceErrorCode = Schemas['ServiceErrorCode'];
export type ServicePrinter = Schemas['ServicePrinter'];
export type BackupFile = Schemas['BackupFile'];
export type StorageReport = Schemas['StorageReport'];
export type StorageClass = Schemas['StorageClass'];
export type PrinterStorage = Schemas['PrinterStorage'];
export type StoragePrinter = Schemas['StoragePrinter'];
export type ForensicsSession = Schemas['ForensicsSession'];
export type ForensicsProbe = Schemas['ForensicsProbe'];
export type ForensicsCapture = Schemas['ForensicsCapture'];
export type ForensicsTimelineRecord = Schemas['ForensicsTimelineRecord'];
export type UserChannelField = Schemas['UserChannelField'];
export type UserChannelView = Schemas['UserChannelView'];
export type NotificationChannelInfo = Schemas['NotificationChannelInfo'];
export type NotificationChannelField = Schemas['NotificationChannelField'];
export type NotificationDestination = Schemas['NotificationDestination'];
export type NotificationTransport = Schemas['NotificationTransport'];
export type SharedNotifications = Schemas['SharedNotifications'];
