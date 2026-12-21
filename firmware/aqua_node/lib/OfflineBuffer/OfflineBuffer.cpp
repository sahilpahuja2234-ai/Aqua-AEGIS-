#include "OfflineBuffer.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

namespace {
// Reads one line (up to and including '\n') into buf. Returns the number of
// bytes consumed, 0 at end of file. *complete is false for a final fragment
// with no '\n' (a half-written line after a power cut).
size_t readLine(FILE* f, char* buf, size_t cap, bool* complete) {
  size_t n = 0;
  int ch;
  *complete = false;
  while ((ch = fgetc(f)) != EOF) {
    if (ch == '\n') {
      *complete = true;
      ++n;
      break;
    }
    if (n + 1 < cap) buf[n] = (char)ch;  // excess bytes are counted, not kept
    ++n;
  }
  size_t kept = (n < cap) ? n : cap - 1;
  if (*complete && kept > 0 && kept == n) kept -= 1;  // drop the '\n' slot
  buf[kept] = '\0';
  return n;
}
}  // namespace

OfflineBuffer::OfflineBuffer(const char* dataPath, const char* offsetPath,
                             const char* tmpPath, size_t maxLines)
    : dataPath_(dataPath),
      offsetPath_(offsetPath),
      tmpPath_(tmpPath),
      maxLines_(maxLines) {}

bool OfflineBuffer::loadOffset() {
  offset_ = 0;
  FILE* f = fopen(offsetPath_, "r");
  if (!f) return true;  // no offset file: start of data file
  char buf[24] = {0};
  if (fgets(buf, sizeof(buf), f)) offset_ = atol(buf);
  fclose(f);
  if (offset_ < 0) offset_ = 0;
  return true;
}

bool OfflineBuffer::saveOffset() {
  FILE* f = fopen(offsetPath_, "w");
  if (!f) return false;
  fprintf(f, "%ld\n", offset_);
  fclose(f);
  return true;
}

bool OfflineBuffer::countLines(bool* partialTail) {
  count_ = 0;
  *partialTail = false;
  FILE* f = fopen(dataPath_, "r");
  if (!f) {
    offset_ = 0;
    return true;  // nothing buffered
  }
  fseek(f, 0, SEEK_END);
  long size = ftell(f);
  if (offset_ > size) offset_ = size;  // stale offset: never skip past end
  fseek(f, offset_, SEEK_SET);
  char buf[kMaxLine + 2];
  bool complete;
  size_t n;
  while ((n = readLine(f, buf, sizeof(buf), &complete)) > 0) {
    if (complete)
      ++count_;
    else
      *partialTail = true;
  }
  fclose(f);
  return true;
}

bool OfflineBuffer::begin() {
  loadOffset();
  bool partial = false;
  countLines(&partial);
  nextOffset_ = -1;
  // A half-written last line or a large consumed prefix: rewrite the file.
  if (partial || offset_ > kCompactBytes) return compact(0);
  if (count_ == 0) {
    remove(dataPath_);
    remove(offsetPath_);
    offset_ = 0;
  }
  return true;
}

bool OfflineBuffer::compact(size_t skipLines) {
  FILE* in = fopen(dataPath_, "r");
  if (!in) {
    count_ = 0;
    offset_ = 0;
    remove(offsetPath_);
    return true;
  }
  FILE* out = fopen(tmpPath_, "w");
  if (!out) {
    fclose(in);
    return false;
  }
  fseek(in, offset_, SEEK_SET);
  char buf[kMaxLine + 2];
  bool complete;
  size_t kept = 0, skipped = 0;
  while (readLine(in, buf, sizeof(buf), &complete) > 0) {
    if (!complete) break;  // drop a half-written tail
    if (skipped < skipLines) {
      ++skipped;
      continue;
    }
    fputs(buf, out);
    fputc('\n', out);
    ++kept;
  }
  fclose(in);
  fclose(out);
  remove(dataPath_);
  if (kept == 0) {
    remove(tmpPath_);
  } else if (rename(tmpPath_, dataPath_) != 0) {
    return false;
  }
  dropped_ += (uint32_t)skipped;
  count_ = kept;
  offset_ = 0;
  nextOffset_ = -1;
  if (kept == 0) {
    remove(offsetPath_);
    return true;
  }
  return saveOffset();
}

bool OfflineBuffer::append(const char* line) {
  size_t len = strlen(line);
  if (len == 0 || len > kMaxLine || memchr(line, '\n', len) != nullptr)
    return false;
  if (count_ >= maxLines_) {
    // Cap reached: drop the oldest lines so the newest reading is kept.
    if (!compact(count_ - maxLines_ + 1)) return false;
  }
  FILE* f = fopen(dataPath_, "a");
  if (!f) return false;
  bool ok = fputs(line, f) >= 0 && fputc('\n', f) != EOF;
  ok = (fflush(f) == 0) && ok;
  fclose(f);
  if (ok) ++count_;
  return ok;
}

bool OfflineBuffer::peek(char* out, size_t cap) {
  if (count_ == 0 || cap == 0) return false;
  FILE* f = fopen(dataPath_, "r");
  if (!f) return false;
  fseek(f, offset_, SEEK_SET);
  bool complete;
  size_t n = readLine(f, out, cap, &complete);
  long after = ftell(f);
  fclose(f);
  if (n == 0 || !complete) return false;
  nextOffset_ = after;
  return true;
}

bool OfflineBuffer::pop() {
  if (count_ == 0) return false;
  if (nextOffset_ < 0) {
    char buf[kMaxLine + 2];
    if (!peek(buf, sizeof(buf))) return false;
  }
  offset_ = nextOffset_;
  nextOffset_ = -1;
  --count_;
  if (count_ == 0) {
    remove(dataPath_);
    remove(offsetPath_);
    offset_ = 0;
    return true;
  }
  if (offset_ > kCompactBytes) return compact(0);
  return saveOffset();
}
