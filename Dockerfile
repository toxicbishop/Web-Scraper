FROM node:24-alpine

WORKDIR /app

RUN npm install --global pnpm@12.30.1
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile --ignore-scripts

COPY . .

EXPOSE 3000
CMD ["pnpm", "run", "dev"]
