const form = document.querySelector("#generate-form");
const submitButton = document.querySelector("#submit-button");
const brandModeInput = document.querySelector("#brand-mode");
const brandModeState = document.querySelector("#brand-mode-state");
brandModeInput.checked = false;
brandModeInput.addEventListener("change", () => {
  brandModeState.textContent = brandModeInput.checked ? "已开启" : "关闭";
});
const statusText = document.querySelector("#status-text");
const result = document.querySelector("#result");
const meta = document.querySelector("#meta");

const frontInput = document.querySelector("#front-image");
const backInput = document.querySelector("#back-image");
const frontPreview = document.querySelector("#front-preview");
const backPreview = document.querySelector("#back-preview");
const frontFileName = document.querySelector("#front-file-name");
const backFileName = document.querySelector("#back-file-name");

const currentUsername = document.querySelector("#current-username");
const currentCredits = document.querySelector("#current-credits");
const currentExpireAt = document.querySelector("#current-expire-at");
const currentStatus = document.querySelector("#current-status");
const logoutButton = document.querySelector("#logout-button");
const generateTab = document.querySelector("#generate-tab");
const historyTab = document.querySelector("#history-tab");
const generateView = document.querySelector("#generate-view");
const historyView = document.querySelector("#history-view");
const historyRefreshButton = document.querySelector("#history-refresh-button");
const historyList = document.querySelector("#history-list");
const historyDetail = document.querySelector("#history-detail");

const allowedTypes = new Set(["image/jpeg", "image/png", "image/webp"]);
const generateTaskPollMs = 2500;
let activeGenerateTaskId = "";
let resultRendered = false;
let historyLoaded = false;
let activeResultGenerationId = "";
let selectedHistoryGenerationId = "";

loadCurrentUser();
frontInput.addEventListener("change", () => updatePreview(frontInput, frontPreview, frontFileName));
backInput.addEventListener("change", () => updatePreview(backInput, backPreview, backFileName));
form.addEventListener("submit", handleSubmit);
logoutButton.addEventListener("click", handleLogout);
generateTab.addEventListener("click", () => showView("generate"));
historyTab.addEventListener("click", () => showView("history"));
historyRefreshButton.addEventListener("click", loadGenerationHistory);

async function loadCurrentUser() {
  try {
    const response = await fetch("/api/me");
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.success) {
      window.location.href = "/login";
      return;
    }

    renderCurrentUser(data.user || {});
  } catch {
    window.location.href = "/login";
  }
}

function renderCurrentUser(user) {
  currentUsername.textContent = user.username || "--";
  currentCredits.textContent =
    user.remaining_credits === undefined || user.remaining_credits === null
      ? "--"
      : String(user.remaining_credits);
  currentExpireAt.textContent = formatBeijingDateTime(user.expire_at);
  currentStatus.textContent = formatAccountStatus(user.status);
}

function showView(viewName) {
  const isHistory = viewName === "history";
  generateView.hidden = isHistory;
  historyView.hidden = !isHistory;
  generateTab.classList.toggle("is-active", !isHistory);
  historyTab.classList.toggle("is-active", isHistory);

  if (isHistory && !historyLoaded) {
    loadGenerationHistory();
  }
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

function formatAccountStatus(status) {
  if (status === "active") {
    return "正常";
  }
  if (status === "suspended") {
    return "已暂停";
  }
  return status || "--";
}

async function handleLogout() {
  logoutButton.disabled = true;
  try {
    await fetch("/api/logout", { method: "POST" });
  } finally {
    window.location.href = "/login";
  }
}

function updatePreview(input, preview, fileName) {
  const file = input.files[0];

  if (!file) {
    fileName.textContent = "未选择文件";
    preview.hidden = true;
    preview.removeAttribute("src");
    return;
  }

  fileName.textContent = file.name;

  if (!allowedTypes.has(file.type)) {
    preview.hidden = true;
    preview.removeAttribute("src");
    setStatus("文件格式错误，请上传 JPG、JPEG、PNG 或 WEBP 图片。", "error");
    return;
  }

  preview.src = URL.createObjectURL(file);
  preview.hidden = false;
  setStatus("图片已选择，可以开始生成。", "ready");
}

async function handleSubmit(event) {
  event.preventDefault();

  const frontFile = frontInput.files[0];
  const backFile = backInput.files[0];

  if (!frontFile) {
    setStatus("请上传服装正面图。", "error");
    return;
  }

  if (!isAllowedImage(frontFile) || (backFile && !isAllowedImage(backFile))) {
    setStatus("文件格式错误，请上传 JPG、JPEG、PNG 或 WEBP 图片。", "error");
    return;
  }

  const formData = new FormData();
  formData.append("brand_mode", brandModeInput.checked ? "baixiaot" : "normal");
  formData.append("front_image", frontFile);
  if (backFile) {
    formData.append("back_image", backFile);
  }

  setLoading(true);
  setStatus("正在生成，请稍候...", "loading");
  activeGenerateTaskId = "";
  activeResultGenerationId = "";
  resultRendered = false;
  meta.hidden = true;
  meta.textContent = "";
  result.className = "result-empty";
  result.textContent = "生成中，请保持页面打开。";

  try {
    const task = await submitGenerateTask(formData);
    activeGenerateTaskId = task.task_id;
    setStatus("生成任务已提交，正在生成...", "loading");
    const data = await pollGenerateTask(task.task_id);

    renderMeta(data);
    if (data.user) {
      renderCurrentUser(data.user);
    }

    if (Array.isArray(data.images) && data.images.length > 0) {
      activeResultGenerationId = data.generation_id || "";
      setStatus("生成完成。", "success");
      renderImagesOnce(data.images, data.marketing || {}, data.task_id || task.task_id);
      historyLoaded = false;
      if (!historyView.hidden) {
        loadGenerationHistory();
      }
    } else {
      setStatus("生成完成，但没有返回图片。", "error");
      result.className = "result-empty";
      result.textContent = "工作流没有返回 data1、data2、data3、data4 图片数据。";
    }
  } catch (error) {
    setStatus(error.message || "生成失败，请稍后重试。", "error");
    result.className = "result-empty";
    result.textContent = "暂无可展示结果。";
  } finally {
    setLoading(false);
  }
}

async function submitGenerateTask(formData) {
  let response;
  try {
    response = await fetch("/api/generate-task", {
      method: "POST",
      body: formData,
    });
  } catch {
    throw new Error("生成任务提交失败，请检查网络后重试。");
  }

  const data = await response.json().catch(() => ({}));
  if (response.status === 401) {
    window.location.href = "/login";
    throw new Error("请先登录后再使用。");
  }
  if (!response.ok || !data.success || !data.task_id) {
    throw new Error(data.detail || "生成任务提交失败，请稍后重试。");
  }
  return data;
}

async function pollGenerateTask(taskId) {
  while (true) {
    await wait(generateTaskPollMs);
    try {
      const response = await fetch(`/api/generate-task/${encodeURIComponent(taskId)}`);
      const data = await response.json().catch(() => ({}));

      if (response.status === 401) {
        window.location.href = "/login";
        throwFatalError("请先登录后再使用。");
      }
      if (!response.ok || !data.success) {
        throwFatalError(data.detail || "获取生成任务状态失败。");
      }
      if (data.status === "success") {
        console.info("GENERATION POLLING STOPPED:", { taskId, status: data.status });
        return data;
      }
      if (data.status === "failed") {
        throwFatalError(data.detail || "生成失败，请稍后重试。");
      }
      setStatus(data.status === "pending" ? "生成任务排队中..." : "正在生成，请稍候...", "loading");
    } catch (error) {
      if (error.fatal) {
        throw error;
      }
      setStatus("正在生成，网络连接不稳定，继续等待...", "loading");
    }
  }
}

function throwFatalError(message) {
  const error = new Error(message);
  error.fatal = true;
  throw error;
}

function wait(ms) {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

function isAllowedImage(file) {
  return file && allowedTypes.has(file.type);
}

function setLoading(isLoading) {
  brandModeInput.disabled = isLoading;
  submitButton.disabled = isLoading;
  submitButton.textContent = isLoading ? "生成中..." : "开始生成";
}

function setStatus(message, state) {
  statusText.textContent = message;
  statusText.dataset.state = state;
}

function renderMeta(data) {
  const usage = data.usage || {};
  const parts = [];

  if (data.execute_id) {
    parts.push(`execute_id: ${data.execute_id}`);
  }

  if (
    usage.input_count !== undefined ||
    usage.output_count !== undefined ||
    usage.token_count !== undefined
  ) {
    parts.push(
      `usage: input ${usage.input_count || 0}, output ${usage.output_count || 0}, token ${
        usage.token_count || 0
      }`
    );
  }

  if (parts.length > 0) {
    meta.textContent = parts.join(" | ");
    meta.hidden = false;
  }
}

function renderImages(images, marketing) {
  renderImagesOnce(images, marketing, activeGenerateTaskId);
}

function renderImagesOnce(images, marketing, taskId) {
  if (resultRendered) {
    console.info("RESULT RENDER SKIPPED:", { taskId, reason: "already_rendered" });
    return;
  }
  resultRendered = true;
  console.info("RESULT RENDER START:", { taskId, imageCount: images.length });

  result.className = "result-content";

  const fragment = document.createDocumentFragment();
  const imageGrid = document.createElement("div");
  imageGrid.className = "image-grid";

  images.slice(0, 4).forEach((imageUrl, index) => {
    const figure = document.createElement("figure");
    figure.className = "generated-image-card";

    const image = document.createElement("img");
    const finalSrc = addImageCacheBuster(imageUrl, taskId);
    image.onload = () => {
      console.info("IMAGE LOAD SUCCESS:", {
        index: index + 1,
        src: image.currentSrc || image.src,
        naturalWidth: image.naturalWidth,
        naturalHeight: image.naturalHeight,
      });
    };
    image.onerror = () => {
      console.error("IMAGE LOAD FAILED:", {
        index: index + 1,
        src: image.currentSrc || image.src,
      });
    };
    image.src = finalSrc;
    image.alt = `AI 生成图片 ${index + 1}`;
    image.loading = "lazy";
    image.referrerPolicy = "no-referrer";

    figure.appendChild(image);
    imageGrid.appendChild(figure);
  });

  fragment.appendChild(imageGrid);

  const marketingBlock = renderMarketing(marketing);
  if (marketingBlock) {
    fragment.appendChild(marketingBlock);
  }

  result.replaceChildren(fragment);
}

function addImageCacheBuster(imageUrl, taskId) {
  const version = encodeURIComponent(taskId || Date.now().toString());
  const separator = imageUrl.includes("?") ? "&" : "?";
  return `${imageUrl}${separator}v=${version}`;
}

async function loadGenerationHistory() {
  historyRefreshButton.disabled = true;
  historyList.innerHTML = "";
  historyList.appendChild(createEmptyState("历史记录加载中..."));
  historyDetail.hidden = true;
  historyDetail.replaceChildren();
  selectedHistoryGenerationId = "";

  try {
    const response = await fetch("/api/generations");
    const data = await response.json().catch(() => ({}));
    if (response.status === 401) {
      window.location.href = "/login";
      return;
    }
    if (!response.ok || !data.success) {
      throw new Error(data.detail || "历史记录加载失败，请稍后重试。");
    }
    historyLoaded = true;
    renderGenerationHistory(data.generations || []);
  } catch (error) {
    historyList.innerHTML = "";
    historyList.appendChild(createEmptyState(error.message || "历史记录加载失败，请稍后重试。"));
  } finally {
    historyRefreshButton.disabled = false;
  }
}

function renderGenerationHistory(generations) {
  historyList.innerHTML = "";
  if (!Array.isArray(generations) || generations.length === 0) {
    historyList.appendChild(createEmptyState("暂无历史生成记录\n完成第一次生成后会显示在这里。"));
    return;
  }

  generations.forEach((generation) => {
    const card = document.createElement("article");
    card.className = "history-card";
    card.dataset.generationId = generation.generation_id;
    card.tabIndex = 0;
    card.setAttribute("role", "button");
    card.setAttribute("aria-label", "查看历史记录详情");
    card.addEventListener("click", () => loadGenerationDetail(generation.generation_id));
    card.addEventListener("keydown", (event) => {
      if (event.target === card && (event.key === "Enter" || event.key === " ")) {
        event.preventDefault();
        loadGenerationDetail(generation.generation_id);
      }
    });

    const header = document.createElement("div");
    header.className = "history-card-header";

    const time = document.createElement("h3");
    time.textContent = formatBeijingDateTime(generation.created_at);
    header.appendChild(time);

    const deleteButton = document.createElement("button");
    deleteButton.type = "button";
    deleteButton.className = "history-delete-button";
    deleteButton.textContent = "删除";
    deleteButton.setAttribute("aria-label", "删除这条历史记录");
    deleteButton.addEventListener("click", (event) => {
      event.stopPropagation();
      deleteGenerationHistory(generation.generation_id, card, deleteButton);
    });
    header.appendChild(deleteButton);

    card.appendChild(header);
    card.appendChild(createHistoryImageGrid(generation.images || [], generation.generation_id, true));
    historyList.appendChild(card);
  });
}

async function deleteGenerationHistory(generationId, card, deleteButton) {
  if (!window.confirm("确定永久删除这条历史记录吗？四张图片、营销文案和历史记录都将删除；已消耗的额度不会退还。")) {
    return;
  }
  deleteButton.disabled = true;
  deleteButton.textContent = "删除中...";
  const feedback = document.createElement("p");
  feedback.className = "history-delete-feedback";
  feedback.setAttribute("role", "alert");
  card.querySelector(".history-delete-feedback")?.remove();

  try {
    const response = await fetch(`/api/generations/${encodeURIComponent(generationId)}`, { method: "DELETE" });
    const data = await response.json().catch(() => ({}));
    if (response.status === 401) {
      window.location.href = "/login";
      return;
    }
    if ((!response.ok || !data.success) && response.status !== 404) {
      const message = typeof data.detail === "string" ? data.detail : "删除失败，请重试。";
      const prefix = data.partial_deletion ? "部分删除失败：" : "删除失败：";
      throw new Error(prefix + message);
    }
    card.remove();
    if (!historyList.querySelector(".history-card")) {
      historyList.appendChild(createEmptyState("暂无历史生成记录\n完成第一次生成后会显示在这里。"));
    }
    if (selectedHistoryGenerationId === generationId) {
      selectedHistoryGenerationId = "";
      historyDetail.hidden = true;
      historyDetail.replaceChildren();
    }
    if (activeResultGenerationId === generationId) {
      activeResultGenerationId = "";
      resultRendered = false;
      result.className = "result-empty";
      result.textContent = "该生成结果已删除。";
      meta.hidden = true;
      meta.textContent = "";
    }
  } catch (error) {
    feedback.textContent = error.message || "删除失败，请重试。";
    card.appendChild(feedback);
    deleteButton.textContent = "重试删除";
    deleteButton.disabled = false;
  }
}

async function loadGenerationDetail(generationId) {
  selectedHistoryGenerationId = generationId;
  historyDetail.hidden = false;
  historyDetail.replaceChildren(createEmptyState("历史详情加载中..."));

  try {
    const response = await fetch(`/api/generations/${encodeURIComponent(generationId)}`);
    const data = await response.json().catch(() => ({}));
    if (response.status === 401) {
      window.location.href = "/login";
      return;
    }
    if (response.status === 404) {
      throw new Error("历史记录不存在。");
    }
    if (!response.ok || !data.success || !data.generation) {
      throw new Error(data.detail || "历史详情加载失败，请稍后重试。");
    }
    if (selectedHistoryGenerationId !== generationId) return;
    renderGenerationDetail(data.generation);
  } catch (error) {
    if (selectedHistoryGenerationId !== generationId) return;
    historyDetail.replaceChildren(createEmptyState(error.message || "历史详情加载失败，请稍后重试。"));
  }
}

function renderGenerationDetail(generation) {
  const fragment = document.createDocumentFragment();

  const title = document.createElement("h3");
  title.textContent = formatBeijingDateTime(generation.created_at);
  fragment.appendChild(title);

  fragment.appendChild(createHistoryImageGrid(generation.images || [], generation.generation_id, false));

  const marketing = createHistoryMarketing(generation);
  if (marketing) {
    fragment.appendChild(marketing);
  }

  historyDetail.replaceChildren(fragment);
}

function createHistoryImageGrid(images, generationId, isThumbnail) {
  const grid = document.createElement("div");
  grid.className = isThumbnail ? "history-thumb-grid" : "image-grid";

  images.slice(0, 4).forEach((imageUrl, index) => {
    const figure = document.createElement("figure");
    figure.className = "generated-image-card";

    const image = document.createElement("img");
    image.src = addImageCacheBuster(imageUrl, generationId);
    image.alt = `历史生成图片 ${index + 1}`;
    image.loading = "lazy";
    image.referrerPolicy = "no-referrer";

    if (isThumbnail) {
      figure.appendChild(image);
    } else {
      const link = document.createElement("a");
      link.href = imageUrl;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.appendChild(image);
      figure.appendChild(link);
    }
    grid.appendChild(figure);
  });

  return grid;
}

function createHistoryMarketing(generation) {
  const block = document.createElement("section");
  block.className = "marketing-block";

  const title = document.createElement("h3");
  title.textContent = "营销文案";
  block.appendChild(title);

  const list = document.createElement("dl");
  appendCopyField(list, "小红书标题", normalizeTitleList(generation.xiaohongshu_titles).join("\n"));
  appendCopyField(list, "小红书正文", generation.xiaohongshu_content || "");
  appendCopyField(list, "朋友圈文案", generation.wechat_copy || "");

  appendMarketingFields(list, generation.marketing || {});
  if (list.children.length === 0) {
    return null;
  }

  block.appendChild(list);
  return block;
}

function appendCopyField(list, label, value) {
  if (!value) {
    return;
  }

  const term = document.createElement("dt");
  term.textContent = label;

  const detail = document.createElement("dd");
  detail.textContent = value;

  const copyButton = document.createElement("button");
  copyButton.className = "copy-button";
  copyButton.type = "button";
  copyButton.textContent = "复制";
  copyButton.addEventListener("click", () => copyText(value, copyButton));

  list.append(term, detail, copyButton);
}

function appendMarketingFields(list, marketing) {
  const shownLabels = new Set(["小红书标题", "小红书正文", "朋友圈文案"]);
  Object.entries(marketing || {}).forEach(([key, value]) => {
    if (value === null || value === "" || shownLabels.has(key)) {
      return;
    }
    const text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
    appendCopyField(list, key, text);
  });
}

function normalizeTitleList(value) {
  if (Array.isArray(value)) {
    return value.map((item) => String(item)).filter(Boolean);
  }
  if (typeof value === "string" && value) {
    return [value];
  }
  return [];
}

async function copyText(value, button) {
  try {
    await navigator.clipboard.writeText(value);
    button.textContent = "已复制";
    window.setTimeout(() => {
      button.textContent = "复制";
    }, 1200);
  } catch {
    button.textContent = "复制失败";
    window.setTimeout(() => {
      button.textContent = "复制";
    }, 1200);
  }
}

function createEmptyState(message) {
  const empty = document.createElement("div");
  empty.className = "result-empty";
  empty.textContent = message;
  return empty;
}

function renderMarketing(marketing) {
  const entries = Object.entries(marketing || {}).filter(([, value]) => value !== null && value !== "");
  if (entries.length === 0) {
    return null;
  }

  const block = document.createElement("section");
  block.className = "marketing-block";

  const title = document.createElement("h3");
  title.textContent = "营销字段";
  block.appendChild(title);

  const list = document.createElement("dl");
  entries.forEach(([key, value]) => {
    const term = document.createElement("dt");
    term.textContent = key;

    const detail = document.createElement("dd");
    detail.textContent = typeof value === "string" ? value : JSON.stringify(value, null, 2);

    list.append(term, detail);
  });

  block.appendChild(list);
  return block;
}
