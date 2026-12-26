FROM node:18-alpine

WORKDIR /app

# Copy package files
COPY package*.json ./

# Install dependencies
RUN npm ci

# Copy application code
COPY . .

# CRA dev server must bind all interfaces inside the container
ENV HOST=0.0.0.0 PORT=3000

# Expose port
EXPOSE 3000

# Start the application
CMD ["npm", "start"]

