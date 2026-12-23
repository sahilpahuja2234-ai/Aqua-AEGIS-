// PC unit tests for the node firmware's portable code (OfflineBuffer and
// NodeMath). Run through pytest (tests/test_firmware_native.py), which shows
// the exact g++ command.
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <set>
#include <string>
#include <vector>

#include "NodeMath.h"
#include "OfflineBuffer.h"

static int failures = 0;
#define CHECK(cond)                                                    \
  do {                                                                 \
    if (!(cond)) {                                                     \
      fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
      ++failures;                                                      \
    }                                                                  \
  } while (0)
#define CHECK_NEAR(a, b, tol) CHECK(fabs((double)(a) - (double)(b)) <= (tol))

static std::string dir;
static std::string p(const char* name) { return dir + "/" + name; }

struct Paths {
  std::string data, off, tmp;
};
static Paths fresh(const char* tag) {
  Paths x{p(tag) + ".jsonl", p(tag) + ".off", p(tag) + ".tmp"};
  remove(x.data.c_str());
  remove(x.off.c_str());
  remove(x.tmp.c_str());
  return x;
}

#include <cinttypes>
#include <cstdint>
#include <cstdio>

static std::string line(int minute, bool bad = false) {
    // ts as integer epoch seconds (2026-12-07 10:00 UTC + minute).
    char b[160];

    const int64_t timestamp = 1796637600LL + 60LL * minute;

    snprintf(
        b,
        sizeof b,
        "{\"device_id\":\"node-01\",\"ts\":%" PRId64 ",%s\"ph\":7.1}",
        timestamp,
        bad ? "\"bad\":true," : ""
    );

    return b;
}

// Fake ingest server: unique on ts (like the real (device_id, ts) key),
// 422 for lines marked bad.
struct FakeServer {
  std::vector<std::string> stored;
  std::set<std::string> keys;
  int post(const std::string& body) {
    if (body.find("\"bad\":true") != std::string::npos) return 422;
    size_t a = body.find("\"ts\":") + 5;
    std::string ts = body.substr(a, body.find(',', a) - a);
    if (keys.insert(ts).second) stored.push_back(body);
    return 200;
  }
};

// Flush the way main.cpp does: 200 and 422 pop, anything else stops.
static void flush(OfflineBuffer& b, FakeServer& s, bool wifiUp,
                  std::vector<std::string>* rejected) {
  char buf[OfflineBuffer::kMaxLine + 2];
  while (wifiUp && b.size() > 0 && b.peek(buf, sizeof buf)) {
    int code = s.post(buf);
    if (code == 200) {
      b.pop();
    } else if (code == 422) {
      if (rejected) rejected->push_back(buf);
      b.pop();
    } else {
      break;
    }
  }
}

static void test_math() {
  float v[30];
  for (int i = 0; i < 30; ++i) v[i] = 1.0f;
  v[0] = 100.0f;   // spike
  v[29] = -50.0f;  // spike
  CHECK_NEAR(nodemath::middleHalfMean(v, 30), 1.0, 1e-6);
  float w[4] = {4, 1, 3, 2};
  CHECK_NEAR(nodemath::middleHalfMean(w, 4), 2.5, 1e-6);  // keeps 2 and 3
  float one[1] = {7};
  CHECK_NEAR(nodemath::middleHalfMean(one, 1), 7.0, 1e-6);
  CHECK(isnan(nodemath::middleHalfMean(one, 0)));

  CHECK(nodemath::tempIsFault(-127.0f));
  CHECK(nodemath::tempIsFault(85.0f));
  CHECK(nodemath::tempIsFault(NAN));
  CHECK(!nodemath::tempIsFault(25.0f));
  CHECK(!nodemath::tempIsFault(84.9f));

  // Eq. (4): at 25 C no change; at 35 C divide by 1.2.
  CHECK_NEAR(nodemath::v25(1.2f, 25.0f), 1.2, 1e-6);
  CHECK_NEAR(nodemath::v25(1.2f, 35.0f), 1.0, 1e-6);
  // Eq. (5) at V25 = 1 V, g = 1: 133.42 - 255.86 + 857.39 = 734.95.
  CHECK_NEAR(nodemath::ec25(1.0f, 25.0f, 1.0f), 734.95, 1e-2);
  CHECK_NEAR(nodemath::ec25(1.2f, 35.0f, 2.0f), 1469.90, 2e-2);
  CHECK_NEAR(nodemath::ec25(0.0f, 25.0f, 1.0f), 0.0, 1e-6);
  // Two-point pH line.
  CHECK_NEAR(nodemath::phFromVoltage(1.5f, -5.0f, 14.5f), 7.0, 1e-5);
  // Eq. (7).
  CHECK_NEAR(nodemath::turbidityIndex(2.0f, 4.0f), 50.0, 1e-5);
  CHECK_NEAR(nodemath::turbidityIndex(4.0f, 4.0f), 0.0, 1e-6);
  CHECK(isnan(nodemath::turbidityIndex(2.0f, 0.0f)));
}

// "Done when: readings survive a 10-minute Wi-Fi cut with no loss or
// duplicate." One reading per minute; Wi-Fi down for minutes 10-19.
static void test_wifi_cut_no_loss_no_duplicate() {
  Paths x = fresh("cut");
  OfflineBuffer b(x.data.c_str(), x.off.c_str(), x.tmp.c_str(), 2000);
  CHECK(b.begin());
  FakeServer s;
  for (int m = 0; m < 30; ++m) {
    CHECK(b.append(line(m).c_str()));
    bool up = !(m >= 10 && m < 20);
    flush(b, s, up, nullptr);
    if (m == 19) CHECK(b.size() == 10);  // ten readings waited in flash
  }
  CHECK(b.size() == 0);
  CHECK(s.stored.size() == 30);
  for (int m = 0; m < 30; ++m) CHECK(s.stored[m] == line(m));  // in order
}

static void test_422_does_not_block_queue() {
  Paths x = fresh("rej");
  OfflineBuffer b(x.data.c_str(), x.off.c_str(), x.tmp.c_str(), 2000);
  CHECK(b.begin());
  FakeServer s;
  std::vector<std::string> rejected;
  CHECK(b.append(line(0).c_str()));
  CHECK(b.append(line(1, true).c_str()));  // the server will reject this
  CHECK(b.append(line(2).c_str()));
  flush(b, s, true, &rejected);
  CHECK(b.size() == 0);
  CHECK(rejected.size() == 1);
  CHECK(s.stored.size() == 2);
}

static void test_survives_reboot_and_resend_is_not_duplicated() {
  Paths x = fresh("boot");
  FakeServer s;
  {
    OfflineBuffer b(x.data.c_str(), x.off.c_str(), x.tmp.c_str(), 2000);
    CHECK(b.begin());
    for (int m = 0; m < 5; ++m) CHECK(b.append(line(m).c_str()));
    // Send the first line, then "lose power" before pop() saves the offset.
    char buf[OfflineBuffer::kMaxLine + 2];
    CHECK(b.peek(buf, sizeof buf));
    CHECK(s.post(buf) == 200);
  }
  OfflineBuffer b2(x.data.c_str(), x.off.c_str(), x.tmp.c_str(), 2000);
  CHECK(b2.begin());
  CHECK(b2.size() == 5);  // nothing lost
  flush(b2, s, true, nullptr);
  CHECK(b2.size() == 0);
  CHECK(s.stored.size() == 5);  // the resent line was not stored twice
}

static void test_half_written_tail_is_dropped() {
  Paths x = fresh("tail");
  FILE* f = fopen(x.data.c_str(), "w");
  fputs((line(0) + "\n" + line(1) + "\n{\"device_id\":\"node-0").c_str(), f);
  fclose(f);
  OfflineBuffer b(x.data.c_str(), x.off.c_str(), x.tmp.c_str(), 2000);
  CHECK(b.begin());
  CHECK(b.size() == 2);
  char buf[OfflineBuffer::kMaxLine + 2];
  CHECK(b.peek(buf, sizeof buf) && line(0) == buf);
  CHECK(b.pop());
  CHECK(b.peek(buf, sizeof buf) && line(1) == buf);
  CHECK(b.pop());
  CHECK(!b.peek(buf, sizeof buf));
}

static void test_cap_drops_oldest() {
  Paths x = fresh("cap");
  OfflineBuffer b(x.data.c_str(), x.off.c_str(), x.tmp.c_str(), 2000);
  CHECK(b.begin());
  for (int i = 0; i < 2005; ++i) {
    char l[64];
    snprintf(l, sizeof l, "{\"n\":%d}", i);
    CHECK(b.append(l));
  }
  CHECK(b.size() == 2000);
  CHECK(b.droppedForCap() == 5);
  char buf[OfflineBuffer::kMaxLine + 2];
  CHECK(b.peek(buf, sizeof buf) && strcmp(buf, "{\"n\":5}") == 0);
  // Drain fully; the consumed prefix passes kCompactBytes on the way.
  size_t n = 0;
  while (b.peek(buf, sizeof buf) && b.pop()) ++n;
  CHECK(n == 2000);
  CHECK(b.size() == 0);
  FILE* f = fopen(x.data.c_str(), "r");
  CHECK(f == nullptr);  // drained buffer removes its file
  if (f) fclose(f);
}

static void test_rejects_bad_lines() {
  Paths x = fresh("bad");
  OfflineBuffer b(x.data.c_str(), x.off.c_str(), x.tmp.c_str(), 10);
  CHECK(b.begin());
  CHECK(!b.append(""));
  CHECK(!b.append("a\nb"));
  std::string big(OfflineBuffer::kMaxLine + 1, 'x');
  CHECK(!b.append(big.c_str()));
  std::string ok(OfflineBuffer::kMaxLine, 'y');
  CHECK(b.append(ok.c_str()));
  char buf[OfflineBuffer::kMaxLine + 2];
  CHECK(b.peek(buf, sizeof buf) && ok == buf);
  CHECK(b.size() == 1);
}

int main(int argc, char** argv) {
  if (argc < 2) {
    fprintf(stderr, "usage: %s <empty temp dir>\n", argv[0]);
    return 2;
  }
  dir = argv[1];
  test_math();
  test_wifi_cut_no_loss_no_duplicate();
  test_422_does_not_block_queue();
  test_survives_reboot_and_resend_is_not_duplicated();
  test_half_written_tail_is_dropped();
  test_cap_drops_oldest();
  test_rejects_bad_lines();
  if (failures) {
    fprintf(stderr, "%d check(s) failed\n", failures);
    return 1;
  }
  printf("all firmware native tests passed\n");
  return 0;
}
