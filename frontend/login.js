const loginForm = document.querySelector("#login-form");
const loginButton = document.querySelector("#login-button");
const loginError = document.querySelector("#login-error");

loginForm.addEventListener("submit", handleLogin);

async function handleLogin(event) {
  event.preventDefault();
  setLoginError("");
  setLoginLoading(true);

  const formData = new FormData(loginForm);
  const username = String(formData.get("username") || "").trim();
  const password = String(formData.get("password") || "");

  try {
    const response = await fetch("/api/login", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ username, password }),
    });

    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.success) {
      throw new Error(data.detail || "登录失败，请检查用户名和密码。");
    }

    window.location.href = data.user?.is_admin ? "/admin" : "/";
  } catch (error) {
    setLoginError(error.message || "登录失败，请稍后重试。");
  } finally {
    setLoginLoading(false);
  }
}

function setLoginLoading(isLoading) {
  loginButton.disabled = isLoading;
  loginButton.textContent = isLoading ? "登录中..." : "登录";
}

function setLoginError(message) {
  loginError.textContent = message;
  loginError.hidden = !message;
}
