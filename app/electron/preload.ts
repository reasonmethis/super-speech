import { contextBridge, ipcRenderer } from "electron";
import { IPC_CHANNELS, type DesktopApi, type RuntimeStatus } from "../src/runtime";

const api: DesktopApi = {
  getStatus: () => ipcRenderer.invoke(IPC_CHANNELS.getStatus),
  loadHistory: (limit) => ipcRenderer.invoke(IPC_CHANNELS.loadHistory, limit),
  getVersions: () => ipcRenderer.invoke(IPC_CHANNELS.getVersions),
  onStatusChange: (listener) => {
    ipcRenderer.on(IPC_CHANNELS.statusChanged, (_event, status: RuntimeStatus) => {
      listener(status);
    });
  },
  prepareSpeech: (speechicleId) =>
    ipcRenderer.invoke(IPC_CHANNELS.prepareSpeech, speechicleId),
  setPaused: (paused) => ipcRenderer.invoke(IPC_CHANNELS.setPaused, paused),
  mutateTimeline: (mutation) =>
    ipcRenderer.invoke(IPC_CHANNELS.mutateTimeline, mutation),
  sendInboxMessage: (speechicleId, text) =>
    ipcRenderer.invoke(IPC_CHANNELS.sendInboxMessage, speechicleId, text),
  getMuteMicrophone: () => ipcRenderer.invoke(IPC_CHANNELS.getMuteMicrophone),
  setMuteMicrophone: (enabled) =>
    ipcRenderer.invoke(IPC_CHANNELS.setMuteMicrophone, enabled),
  getWaitForQuiet: () => ipcRenderer.invoke(IPC_CHANNELS.getWaitForQuiet),
  setWaitForQuiet: (enabled) =>
    ipcRenderer.invoke(IPC_CHANNELS.setWaitForQuiet, enabled),
  getWaitingChime: () => ipcRenderer.invoke(IPC_CHANNELS.getWaitingChime),
  setWaitingChime: (enabled) =>
    ipcRenderer.invoke(IPC_CHANNELS.setWaitingChime, enabled),
  copyText: (text) => ipcRenderer.invoke(IPC_CHANNELS.copyText, text),
  openSetup: () => ipcRenderer.invoke(IPC_CHANNELS.openSetup),
  minimize: () => ipcRenderer.invoke(IPC_CHANNELS.minimize),
  toggleMaximize: () => ipcRenderer.invoke(IPC_CHANNELS.toggleMaximize),
  onMaximizedChange: (listener) => {
    ipcRenderer.on(IPC_CHANNELS.maximizedChanged, (_event, maximized: boolean) => {
      listener(maximized);
    });
  },
  hide: () => ipcRenderer.invoke(IPC_CHANNELS.hide),
};

contextBridge.exposeInMainWorld("superSpeech", api);
