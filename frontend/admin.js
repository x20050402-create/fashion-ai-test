const adminUsername = document.querySelector("#admin-username");
const adminLogoutButton = document.querySelector("#admin-logout-button");
const createUserForm = document.querySelector("#create-user-form");
const newExpireAtInput = document.querySelector("#new-expire-at");
const refreshUsersButton = document.querySelector("#refresh-users-button");
const adminMessage = document.querySelector("#admin-message");
const usersTableBody = document.querySelector("#users-table-body");
const ADMIN_MESSAGE_CLEAR_MS = 2500;
const ADMIN_ERROR_CLEAR_MS = 6000;

let currentAdmin = null;
let adminMessageTimer = null;

adminLogoutButton.addEventListener("click", handleLogout);
createUserForm.addEventListener("submit", handleCreateUser);
refreshUsersButton.addEventListener("click", () => loadUsers({ showSuccess: true }));

setDefaultExpireAt();
initializeAdminPage();

async function initializeAdminPage() {
  const isAdmin = await loadAdmin();
  if (isAdmin) {
    await loadUsers();
  }
}

async function loadAdmin() {
  try {
    const response = await fetch("/api/me");
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.success || !data.user?.is_admin) {
      window.location.href = "/login";
      return false;
    }
    currentAdmin = data.user;
    adminUsername.textContent = data.user.username || "--";
    return true;
  } catch {
    window.location.href = "/login";
    return false;
  }
}

async function loadUsers({ showSuccess = false } = {}) {
  setAdminMessage("正在加载用户...", "loading");
  try {
    const response = await fetch("/api/admin/users");
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.success) {
      throw new Error(data.detail || "加载用户失败。");
    }
    renderUsers(data.users || []);
    if (showSuccess) {
      setAdminMessage("用户列表已更新。", "success");
    } else {
      clearAdminMessage();
    }
  } catch (error) {
    setAdminMessage(error.message || "加载用户失败。", "error");
  }
}

async function handleCreateUser(event) {
  event.preventDefault();
  const formData = new FormData(createUserForm);
  const payload = {
    username: String(formData.get("username") || "").trim(),
    password: String(formData.get("password") || ""),
    remaining_credits: Number(formData.get("remaining_credits") || 0),
    plan: String(formData.get("plan") || "").trim(),
    expire_at: String(formData.get("expire_at") || ""),
  };

  try {
    await postJson("/api/admin/users", payload);
    createUserForm.reset();
    setDefaultExpireAt();
    await loadUsers();
    setAdminMessage("用户创建成功。", "success");
  } catch (error) {
    setAdminMessage(error.message || "创建用户失败。", "error");
  }
}

async function handleLogout() {
  adminLogoutButton.disabled = true;
  try {
    await fetch("/api/logout", { method: "POST" });
  } finally {
    window.location.href = "/login";
  }
}

function renderUsers(users) {
  usersTableBody.replaceChildren();
  const fragment = document.createDocumentFragment();

  users.forEach((user) => {
    const row = document.createElement("tr");
    row.append(
      tableCell(user.username),
      tableCell(String(user.remaining_credits)),
      tableCell(user.plan || "--"),
      tableCell(formatBeijingDateTime(user.expire_at)),
      tableCell(formatAccountStatus(user.status)),
      tableCell(formatBeijingDateTime(user.created_at)),
      actionCell(user)
    );
    fragment.appendChild(row);
  });

  usersTableBody.appendChild(fragment);
}

function tableCell(text) {
  const cell = document.createElement("td");
  cell.textContent = text || "--";
  return cell;
}

function actionCell(user) {
  const cell = document.createElement("td");
  const actions = document.createElement("div");
  actions.className = "admin-actions";

  const passwordInput = adminInput("password", "新密码");
  const passwordButton = adminButton("改密码", async () => {
    await runAction(`/api/admin/users/${user.id}/password`, { password: passwordInput.value }, "密码已更新。");
    passwordInput.value = "";
  });

  const creditsInput = adminInput("number", "次数");
  creditsInput.step = "1";
  const addButton = adminButton("加额度", async () => {
    const amount = getCreditAdjustmentAmount(creditsInput, user, "add");
    if (amount === null) {
      return;
    }
    await runAction(`/api/admin/users/${user.id}/credits`, { amount }, "额度已增加。");
    creditsInput.value = "";
  });
  const subtractButton = adminButton("减额度", async () => {
    const amount = getCreditAdjustmentAmount(creditsInput, user, "subtract");
    if (amount === null) {
      return;
    }
    await runAction(`/api/admin/users/${user.id}/credits`, { amount }, "额度已减少。");
    creditsInput.value = "";
  });

  const expireInput = adminInput("datetime-local", "到期时间");
  expireInput.value = toDateTimeLocal(user.expire_at);
  const expireButton = adminButton("改到期", async () => {
    await runAction(`/api/admin/users/${user.id}/expire-at`, { expire_at: expireInput.value }, "到期时间已更新。");
  });

  const nextStatus = user.status === "suspended" ? "active" : "suspended";
  const statusButton = adminButton(user.status === "suspended" ? "恢复" : "暂停", async () => {
    await runAction(`/api/admin/users/${user.id}/status`, { status: nextStatus }, "账号状态已更新。");
  });

  actions.append(
    passwordInput,
    passwordButton,
    creditsInput,
    addButton,
    subtractButton,
    expireInput,
    expireButton,
    statusButton
  );

  if (canDeleteUser(user)) {
    const deleteButton = adminButton("删除", async () => {
      await deleteUser(user);
    });
    deleteButton.dataset.action = "delete-user";
    actions.append(deleteButton);
  }

  cell.appendChild(actions);
  return cell;
}

function adminInput(type, placeholder) {
  const input = document.createElement("input");
  input.type = type;
  input.placeholder = placeholder;
  input.className = "admin-inline-input";
  return input;
}

function adminButton(text, onClick) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "secondary-button";
  button.textContent = text;
  button.addEventListener("click", onClick);
  return button;
}

async function runAction(url, payload, successMessage) {
  try {
    await postJson(url, payload);
    await loadUsers();
    setAdminMessage(successMessage, "success");
  } catch (error) {
    setAdminMessage(error.message || "操作失败。", "error");
  }
}

async function deleteUser(user) {
  const confirmed = window.confirm(`确认删除用户 ${user.username}？删除后该账号将无法继续登录。`);
  if (!confirmed) {
    return;
  }

  try {
    const response = await fetch(`/api/admin/users/${user.id}`, { method: "DELETE" });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.success) {
      throw new Error(data.detail || "删除用户失败。");
    }
    await loadUsers();
    setAdminMessage("用户已删除。", "success");
  } catch (error) {
    setAdminMessage(error.message || "删除用户失败。", "error");
  }
}

function canDeleteUser(user) {
  if (user.username === "admin") {
    return false;
  }
  return !currentAdmin || Number(user.id) !== Number(currentAdmin.id);
}

function getCreditAdjustmentAmount(input, user, action) {
  const rawValue = input.value.trim();
  if (!rawValue) {
    setAdminMessage(input.validity?.badInput ? "请输入有效的额度数值。" : "请输入额度。", "error");
    return null;
  }

  const value = Number(rawValue);
  if (!Number.isFinite(value)) {
    setAdminMessage("请输入有效的额度数值。", "error");
    return null;
  }

  if (!Number.isInteger(value)) {
    setAdminMessage("额度必须为整数。", "error");
    return null;
  }

  if (value <= 0) {
    setAdminMessage("请输入有效的额度数值。", "error");
    return null;
  }

  if (action === "subtract" && Number(user.remaining_credits) - value < 0) {
    setAdminMessage("剩余额度不能小于 0。", "error");
    return null;
  }

  return action === "subtract" ? -value : value;
}

async function postJson(url, payload) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || !data.success) {
    throw new Error(data.detail || "操作失败。");
  }
  return data;
}

function formatBeijingDateTime(value) {
  if (!value) {
    return "--";
  }

  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return "--";
  }

  const parts = new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  })
    .formatToParts(date)
    .reduce((result, part) => {
      result[part.type] = part.value;
      return result;
    }, {});

  return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}`;
}

function toDateTimeLocal(value) {
  const formatted = formatBeijingDateTime(value);
  return formatted === "--" ? "" : formatted.replace(" ", "T");
}

function formatAccountStatus(status) {
  if (status === "active") {
    return "正常";
  }
  if (status === "suspended") {
    return "已暂停";
  }
  return status || "--";
}

function setDefaultExpireAt() {
  const defaultDate = new Date(Date.now() + 30 * 24 * 60 * 60 * 1000);
  const parts = new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  })
    .formatToParts(defaultDate)
    .reduce((result, part) => {
      result[part.type] = part.value;
      return result;
    }, {});

  newExpireAtInput.value = `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`;
}

function setAdminMessage(message, state) {
  if (adminMessageTimer) {
    window.clearTimeout(adminMessageTimer);
    adminMessageTimer = null;
  }

  adminMessage.textContent = message;
  adminMessage.dataset.state = state;

  const clearAfter =
    state === "success" ? ADMIN_MESSAGE_CLEAR_MS : state === "error" ? ADMIN_ERROR_CLEAR_MS : 0;
  if (clearAfter > 0) {
    adminMessageTimer = window.setTimeout(clearAdminMessage, clearAfter);
  }
}

function clearAdminMessage() {
  if (adminMessageTimer) {
    window.clearTimeout(adminMessageTimer);
    adminMessageTimer = null;
  }
  adminMessage.textContent = "";
  delete adminMessage.dataset.state;
}
