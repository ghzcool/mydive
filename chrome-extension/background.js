// MyDive Browser Bridge — connects the user's Chrome browser/profile to MyDive.
// It polls the local MyDive bridge server and exposes Chrome tabs + CDP commands
// through chrome.debugger (like a lightweight DevTools/plugin bridge).

const PORTS = [39217, 39218, 39219, 39220];
const attached = new Map();
let pollingStarted = false;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function ensureAttached(tabId) {
  if (attached.has(tabId)) return;
  try {
    await chrome.debugger.attach({ tabId }, "1.3");
    attached.set(tabId, true);
  } catch (e) {
    const msg = String((e && e.message) || e);
    if (msg.includes("Already attached")) {
      attached.set(tabId, true);
      return;
    }
    throw new Error(
      "Cannot attach Chrome debugger to tab " + tabId + ": " + msg +
      ". Close DevTools for this tab (if open) and try again."
    );
  }
}

chrome.debugger.onDetach.addListener((source) => {
  if (source && source.tabId !== undefined) attached.delete(source.tabId);
});
chrome.tabs.onRemoved.addListener((tabId) => attached.delete(tabId));

async function getActiveTab() {
  let tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (!tabs.length) tabs = await chrome.tabs.query({ active: true });
  return tabs.length ? tabs[0] : null;
}

async function waitTabComplete(tabId, timeoutMs) {
  const start = Date.now();
  const timeout = Number(timeoutMs || 30000);
  while (Date.now() - start < timeout) {
    try {
      const tab = await chrome.tabs.get(tabId);
      if (tab && tab.status === "complete" && tab.url && tab.url !== "about:blank") {
        return tab;
      }
    } catch (e) {
      // tab may still be loading/created
    }
    await sleep(200);
  }
  try {
    return await chrome.tabs.get(tabId);
  } catch (e) {
    return null;
  }
}

async function tabInfo(tab) {
  if (!tab) return null;
  return {
    id: tab.id,
    url: tab.url || "",
    title: tab.title || "",
    active: !!tab.active,
    windowId: tab.windowId,
  };
}

async function commandTabsInfo(params) {
  let tab = null;
  if (params.tab_id !== undefined && params.tab_id !== null) {
    tab = await chrome.tabs.get(Number(params.tab_id));
  } else {
    tab = await getActiveTab();
  }
  return { tab: await tabInfo(tab) };
}

async function commandTabsList() {
  const tabs = await chrome.tabs.query({});
  const out = [];
  for (const tab of tabs) out.push(await tabInfo(tab));
  return { tabs: out };
}

async function commandTabsCreate(params) {
  const url = String(params.url || "");
  const active = params.active !== false;
  const tab = await chrome.tabs.create({ url, active });
  const done = await waitTabComplete(tab.id, params.timeout_ms);
  return { tab: await tabInfo(done || tab) };
}

async function commandTabsUpdate(params) {
  const tabId = Number(params.tab_id);
  const url = String(params.url || "");
  await chrome.tabs.update(tabId, { url, active: params.active !== false });
  const done = await waitTabComplete(tabId, params.timeout_ms);
  return { tab: await tabInfo(done) };
}

async function commandTabsActivate(params) {
  const tabId = Number(params.tab_id);
  if (!tabId) throw new Error("tab_id is required");
  const tab = await chrome.tabs.update(tabId, { active: true });
  if (tab && tab.windowId !== undefined) {
    try {
      await chrome.windows.update(tab.windowId, { focused: true });
    } catch (e) {
      // window focus may be restricted; tab is still activated
    }
  }
  return { tab: await tabInfo(tab) };
}

async function commandTabsClose(params) {
  let tabId = params.tab_id;
  if (tabId === undefined || tabId === null) {
    const tab = await getActiveTab();
    tabId = tab ? tab.id : null;
  }
  if (tabId === null || tabId === undefined) throw new Error("no active tab");
  await chrome.tabs.remove(Number(tabId));
  return { closed: Number(tabId) };
}

async function commandCdp(params) {
  const method = String(params.method || "");
  if (!method) throw new Error("method is required");
  let tabId = params.tab_id;
  if (tabId === undefined || tabId === null) {
    const tab = await getActiveTab();
    if (!tab) throw new Error("no active tab");
    tabId = tab.id;
  }
  tabId = Number(tabId);
  await ensureAttached(tabId);
  return await chrome.debugger.sendCommand({ tabId }, method, params.params || {});
}

async function commandDetachAll() {
  const ids = Array.from(attached.keys());
  attached.clear();
  for (const id of ids) {
    try {
      await chrome.debugger.detach({ tabId: id });
    } catch (e) {
      // already detached
    }
  }
  return { detached: ids.length };
}

async function handleCommand(cmd) {
  const action = String(cmd.action || "");
  const params = cmd.params || {};
  switch (action) {
    case "tabs_info":
      return await commandTabsInfo(params);
    case "tabs_list":
      return await commandTabsList(params);
    case "tabs_create":
      return await commandTabsCreate(params);
    case "tabs_update":
      return await commandTabsUpdate(params);
    case "tabs_activate":
      return await commandTabsActivate(params);
    case "tabs_close":
      return await commandTabsClose(params);
    case "cdp":
      return await commandCdp(params);
    case "detach_all":
      return await commandDetachAll(params);
    default:
      throw new Error("unknown MyDive bridge action: " + action);
  }
}

async function pollOnce() {
  for (const port of PORTS) {
    try {
      const res = await fetch(
        `http://127.0.0.1:${port}/poll?client=${encodeURIComponent(chrome.runtime.id)}`,
        { cache: "no-store" }
      );
      if (!res.ok) continue;
      const data = await res.json();
      if (data && data.command) {
        const cmd = data.command;
        let ok = true;
        let result = null;
        let error = "";
        try {
          result = await handleCommand(cmd);
        } catch (e) {
          ok = false;
          error = String((e && e.message) || e);
        }
        try {
          await fetch(`http://127.0.0.1:${port}/result`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id: cmd.id, ok, result, error }),
          });
        } catch (e) {
          // server may be gone; next poll will reconnect
        }
      }
      return;
    } catch (e) {
      // try the next port
    }
  }
}

async function pollLoop() {
  while (true) {
    try {
      // Extension API activity keeps the MV3 service worker alive while Chrome is open.
      await chrome.runtime.getPlatformInfo();
      await pollOnce();
    } catch (e) {
      // ignore and keep polling
    }
    await sleep(250);
  }
}

function startPolling() {
  if (pollingStarted) return;
  pollingStarted = true;
  pollLoop();
}

chrome.runtime.onInstalled.addListener(() => {
  startPolling();
  try {
    chrome.alarms.create("mydive-poll", { periodInMinutes: 0.5 });
  } catch (e) {}
});
chrome.runtime.onStartup.addListener(() => {
  startPolling();
  try {
    chrome.alarms.create("mydive-poll", { periodInMinutes: 0.5 });
  } catch (e) {}
});
chrome.alarms.onAlarm.addListener(() => startPolling());
chrome.action.onClicked.addListener(() => startPolling());

startPolling();
