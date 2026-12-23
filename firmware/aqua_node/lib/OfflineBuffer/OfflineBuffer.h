// OfflineBuffer: a first-in-first-out queue of JSON lines kept in a flash
// file, so readings survive Wi-Fi cuts and reboots.
//
// Fixes the two faults in the report's Appendix A sketch:
//   1. The old sketch rebuilt the whole buffer as a String in RAM. Here every
//      operation streams the file through a fixed line buffer (kMaxLine), so
//      RAM use does not grow with the number of buffered readings.
//   2. The old sketch stopped at a rejected line, so one bad old reading
//      blocked every later one. Here the caller pops a line after HTTP 422
//      (after logging it), and the queue moves on.
//
// Layout: `dataPath` holds newline-terminated lines. `offsetPath` holds the
// byte offset of the oldest unsent line, so sending does not rewrite the
// file. The file is compacted (copied from the offset, line by line) when it
// is drained, when the consumed prefix grows past kCompactBytes, or when the
// cap is reached, in which case the oldest lines are dropped and counted.
//
// Uses only C stdio, so it runs on a PC for tests and on the ESP32 through
// the LittleFS VFS mount (paths such as "/littlefs/buf.jsonl").
//
// Power-cut safety: a reading is appended before it is sent and popped only
// after the server answers 200 (or 422). If power fails between the answer
// and the offset write, the line is sent again; the server's unique
// (device_id, ts) key turns that into "stored": false, so nothing is
// duplicated. A half-written last line is discarded by begin().
#pragma once

#include <stddef.h>
#include <stdint.h>

class OfflineBuffer {
 public:
  static const size_t kMaxLine = 480;         // longest line accepted (bytes)
  static const long kCompactBytes = 32768;     // compact when prefix exceeds

  OfflineBuffer(const char* dataPath, const char* offsetPath,
                const char* tmpPath, size_t maxLines);

  // Reads the stored offset, removes any half-written last line and counts
  // the lines still queued. Call once after the file system is mounted.
  bool begin();

  // Adds one line (no '\n' inside, at most kMaxLine bytes). If the queue is
  // full, the oldest line is dropped first and droppedForCap() goes up.
  bool append(const char* line);

  // Copies the oldest line, without its '\n', into out. False if empty.
  bool peek(char* out, size_t cap);

  // Removes the oldest line. Call after HTTP 200, or after logging a 422.
  bool pop();

  size_t size() const { return count_; }
  uint32_t droppedForCap() const { return dropped_; }

 private:
  bool loadOffset();
  bool saveOffset();
  bool compact(size_t skipLines);   // copy from offset, skipping N lines
  bool countLines(bool* partialTail);

  const char* dataPath_;
  const char* offsetPath_;
  const char* tmpPath_;
  size_t maxLines_;
  long offset_ = 0;
  long nextOffset_ = -1;  // offset after the line returned by peek()
  size_t count_ = 0;
  uint32_t dropped_ = 0;
};
