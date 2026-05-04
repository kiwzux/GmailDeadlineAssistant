const API = "http://127.0.0.1:8787";

async function checkUnreadDeadlines() {
  try {
    const response = await fetch(`${API}/unread-deadlines`);
    if (!response.ok) return;
    const data = await response.json();
    const count = (data.messages || []).length;
    await chrome.action.setBadgeText({ text: count > 0 ? String(count) : "" });
    await chrome.action.setBadgeBackgroundColor({ color: "#1b8f3e" });
  } catch (e) {
    // Backend may be offline. Ignore silently in background.
  }
}

chrome.runtime.onInstalled.addListener(() => {
  chrome.alarms.create("deadline-poll", { periodInMinutes: 1 });
  checkUnreadDeadlines();
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "deadline-poll") {
    checkUnreadDeadlines();
  }
});
