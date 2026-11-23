# The HouseMind demo server: standard library only, so a slim Python image is enough.
FROM python:3.13-slim
WORKDIR /app
COPY server.py house-rules.json ./
COPY static ./static
ENV DEMO_HOST=0.0.0.0
EXPOSE 8765
CMD ["python", "server.py"]
