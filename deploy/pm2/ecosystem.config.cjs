// PM2 config for Filmzwilling (docs/DEPLOYMENT.md). PM2 itself runs as root, the app runs as
// the unprivileged user "filmzwilling" and listens on 127.0.0.1 only (nginx proxies to it).
//   sudo pm2 start deploy/pm2/ecosystem.config.cjs && sudo pm2 save
const APP_DIR = "/var/www/apps/filmzwilling";

module.exports = {
  apps: [
    {
      name: "filmzwilling",
      cwd: APP_DIR, // .env and ./data are read from here
      script: `${APP_DIR}/.venv/bin/filmzwilling`,
      args: "serve --host 127.0.0.1 --port 3001",
      interpreter: "none",
      uid: "filmzwilling",
      gid: "filmzwilling",
      env: {
        HOME: APP_DIR,
        FILMZWILLING_SECURE_COOKIES: "1",
        PYTHONUNBUFFERED: "1",
        PYTHONDONTWRITEBYTECODE: "1",
      },
      autorestart: true,
      max_memory_restart: "4G",
      kill_timeout: 10000,
      time: true,
    },
  ],
};
