const form = document.querySelector("#generate-form");
const submitButton = document.querySelector("#submit-button");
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

const allowedTypes = new Set(["image/jpeg", "image/png", "image/webp"]);
const generateTaskPollMs = 2500;
let activeGenerateTaskId = "";
let resultRendered = false;

loadCurrentUser();
frontInput.addEventListener("change", () => updatePreview(frontInput, frontPreview, frontFileName));
backInput.addEventListener("change", () => updatePreview(backInput, backPreview, backFileName));
form.addEventListener("submit", handleSubmit);
logoutButton.addEventListener("click", handleLogout);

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
  formData.append("front_image", frontFile);
  if (backFile) {
    formData.append("back_image", backFile);
  }

  setLoading(true);
  setStatus("正在生成，请稍候...", "loading");
  activeGenerateTaskId = "";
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
      setStatus("生成完成。", "success");
      renderImagesOnce(data.images, data.marketing || {}, data.task_id || task.task_id);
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
