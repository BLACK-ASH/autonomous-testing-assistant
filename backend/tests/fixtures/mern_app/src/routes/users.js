const express = require('express');
const router = express.Router();

router.get('/', listUsers);
router.post('/', createUser);

function listUsers(req, res) {
  return res.json([]);
}

function createUser(req, res) {
  return res.status(201).json({ id: '1' });
}

module.exports = router;
