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
  meta.hidden = true;
  meta.textContent = "";
  result.className = "result-empty";
  result.textContent = "生成中，请保持页面打开。";

  try {
    const response = await fetch("/api/generate", {
      method: "POST",
      body: formData,
    });

    const data = await response.json().catch(() => ({}));

    if (response.status === 401) {
      window.location.href = "/login";
      return;
    }

    if (!response.ok || !data.success) {
      throw new Error(data.detail || "生成失败，请稍后重试。");
    }

    renderMeta(data);
    if (data.user) {
      renderCurrentUser(data.user);
    }

    if (Array.isArray(data.images) && data.images.length > 0) {
      setStatus("生成完成。", "success");
      renderImages(data.images, data.marketing || {});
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
  result.className = "result-content";

  const fragment = document.createDocumentFragment();
  const imageGrid = document.createElement("div");
  imageGrid.className = "image-grid";

  images.slice(0, 4).forEach((imageUrl, index) => {
    const figure = document.createElement("figure");
    figure.className = "generated-image-card";

    const image = document.createElement("img");
    image.src = proxiedImageUrl(imageUrl, index);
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

function proxiedImageUrl(imageUrl, index) {
  const params = new URLSearchParams({
    url: String(imageUrl || ""),
    index: String(index + 1),
  });
  return `/api/image-proxy?${params.toString()}`;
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
