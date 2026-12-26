function renderUsers(users) {
  const root = document.getElementById("users");
  if (!root) return;
  root.textContent = users.map((u) => u.name).join(", ");
}

function renderProjects(projects) {
  const root = document.getElementById("projects");
  if (!root) return;
  root.textContent = projects.map((p) => p.title).join(", ");
}

function onLoad() {
  return Promise.all([
    fetch("/api/users")
      .then((r) => r.json())
      .then((data) => renderUsers(data.users || [])),
    fetch("/api/projects")
      .then((r) => r.json())
      .then((data) => renderProjects(data.projects || [])),
  ]);
}

function boot() {
  window.addEventListener("load", onLoad);
}

if (typeof window !== "undefined") {
  boot();
}
