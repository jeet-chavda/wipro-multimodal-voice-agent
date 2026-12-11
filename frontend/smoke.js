const button = document.querySelector("#run");
const status = document.querySelector("#status");

button.addEventListener("click", () => {
  const url = new URL("/ws", window.location.href);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocket(url);
  let sessionId;
  let receivedPong = false;

  button.disabled = true;
  status.textContent = "Checking the local WebSocket…";
  const timeout = window.setTimeout(() => {
    status.textContent = "The local WebSocket check timed out.";
    socket.close();
  }, 5000);

  socket.addEventListener("message", ({ data }) => {
    let message;
    try {
      message = JSON.parse(data);
    } catch {
      socket.close();
      return;
    }
    if (message?.version !== 1 || message.mode !== "mock") {
      socket.close();
    } else if (message.type === "ready" && !sessionId && message.session_id) {
      sessionId = message.session_id;
      socket.send(JSON.stringify({ version: 1, type: "ping" }));
    } else if (message.type === "pong" && sessionId && message.session_id === sessionId && !receivedPong) {
      receivedPong = true;
      socket.send(JSON.stringify({ version: 1, type: "stop" }));
    } else {
      socket.close();
    }
  });

  socket.addEventListener("close", ({ code }) => {
    window.clearTimeout(timeout);
    button.disabled = false;
    if (status.textContent === "Checking the local WebSocket…") {
      status.textContent = receivedPong && code === 1000
        ? "Mock WebSocket check passed."
        : "Mock WebSocket check failed. Verify that the local server is running.";
    }
  });
});
