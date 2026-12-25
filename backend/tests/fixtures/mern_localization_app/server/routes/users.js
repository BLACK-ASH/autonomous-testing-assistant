function getUser(req, res) {
  // seeded defect: missing null check
  const user = req.db.find(req.params.id);
  return res.json({ name: user.name });
}

module.exports = { getUser };
