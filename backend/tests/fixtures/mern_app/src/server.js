const express = require('express');
const userRouter = require('./routes/users');

const app = express();
app.use(express.json());
app.use('/api/users', userRouter);
app.get('/health', (req, res) => res.json({ ok: true }));

module.exports = app;
