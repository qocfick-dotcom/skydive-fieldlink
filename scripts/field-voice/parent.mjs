// A Windows service process cannot send POSIX SIGTERM to its child. End
// the call on EOF, including when the parent exits unexpectedly.
process.stdin.once('end', () => {
  if (!process.emit('SIGTERM')) process.exit(0);
});
process.stdin.resume();
