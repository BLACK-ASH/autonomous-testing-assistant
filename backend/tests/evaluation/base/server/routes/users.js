const USERS = [
  { id: "1", name: "Ada", email: "ada@example.test" },
  { id: "2", name: "Grace", email: "grace@example.test" },
];

function listUsers(req, res) {
  return res.json(200, { users: USERS });
}

function getUser(req, res) {
  const user = USERS.find((u) => u.id === req.params.id);
  if (!user) return res.json(404, { error: "user not found" });
  return res.json(200, { user });
}

function createUser(req, res) {
  const body = req.body || {};
  if (!body.name || !body.email) return res.json(400, { error: "name and email required" });
  const user = { id: String(USERS.length + 1), name: body.name, email: body.email };
  USERS.push(user);
  return res.json(201, { user });
}

function updateUser(req, res) {
  const user = USERS.find((u) => u.id === req.params.id);
  if (!user) return res.json(404, { error: "user not found" });
  const name = (req.body && req.body.name) || user.name;
  const email = (req.body && req.body.email) || user.email;
  user.name = String(name);
  user.email = String(email);
  return res.json(200, { user });
}

function deleteUser(req, res) {
  const index = USERS.findIndex((u) => u.id === req.params.id);
  if (index === -1) return res.json(404, { error: "user not found" });
  USERS.splice(index, 1);
  return res.json(200, { deleted: req.params.id });
}

function mountUserRoutes(app) {
  app.get("/api/users", listUsers);
  app.get("/api/users/:id", getUser);
  app.post("/api/users", createUser);
  app.put("/api/users/:id", updateUser);
  app.delete("/api/users/:id", deleteUser);
}

module.exports = { USERS, listUsers, getUser, createUser, updateUser, deleteUser, mountUserRoutes };
