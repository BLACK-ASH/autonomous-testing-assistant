const PROJECTS = [
  { id: "p1", title: "Alpha", status: "active" },
  { id: "p2", title: "Beta", status: "archived" },
];

function listProjects(req, res) {
  const url = new URL(req.url, "http://127.0.0.1");
  const status = url.searchParams.get("status");
  const items = status ? PROJECTS.filter((p) => p.status === status) : PROJECTS;
  return res.json(200, { projects: items });
}

function getProject(req, res) {
  const project = PROJECTS.find((p) => p.id === req.params.id);
  if (!project) return res.json(404, { error: "project not found" });
  return res.json(200, { project });
}

function createProject(req, res) {
  const body = req.body || {};
  if (!body.title) return res.json(400, { error: "title required" });
  const project = {
    id: `p${PROJECTS.length + 1}`,
    title: String(body.title),
    status: body.status === "archived" ? "archived" : "active",
  };
  PROJECTS.push(project);
  return res.json(201, { project });
}

function deleteProject(req, res) {
  if (!req.headers["x-api-token"]) return res.json(403, { error: "token required" });
  const index = PROJECTS.findIndex((p) => p.id === req.params.id);
  if (index === -1) return res.json(404, { error: "project not found" });
  PROJECTS.splice(index, 1);
  return res.json(200, { deleted: req.params.id });
}

function mountProjectRoutes(app) {
  app.get("/api/projects", listProjects);
  app.get("/api/projects/:id", getProject);
  app.post("/api/projects", createProject);
  app.delete("/api/projects/:id", deleteProject);
}

module.exports = {
  PROJECTS,
  listProjects,
  getProject,
  createProject,
  deleteProject,
  mountProjectRoutes,
};
