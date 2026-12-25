const { getUser } = require('./routes/users');

function mount(app) {
  app.get('/api/users/:id', getUser);
}

module.exports = { mount };
