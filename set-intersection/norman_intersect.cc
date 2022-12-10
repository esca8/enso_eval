/*
 * Copyright (c) 2022, Carnegie Mellon University
 *
 * Redistribution and use in source and binary forms, with or without
 * modification, are permitted (subject to the limitations in the disclaimer
 * below) provided that the following conditions are met:
 *
 *      * Redistributions of source code must retain the above copyright notice,
 *      this list of conditions and the following disclaimer.
 *
 *      * Redistributions in binary form must reproduce the above copyright
 *      notice, this list of conditions and the following disclaimer in the
 *      documentation and/or other materials provided with the distribution.
 *
 *      * Neither the name of the copyright holder nor the names of its
 *      contributors may be used to endorse or promote products derived from
 *      this software without specific prior written permission.
 *
 * NO EXPRESS OR IMPLIED LICENSES TO ANY PARTY'S PATENT RIGHTS ARE GRANTED BY
 * THIS LICENSE. THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND
 * CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT
 * NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A
 * PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR
 * CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL,
 * EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO,
 * PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS;
 * OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY,
 * WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR
 * OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF
 * ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
 */

#include <norman/consts.h>
#include <norman/helpers.h>
#include <norman/socket.h>
#include <pthread.h>
#include <rte_errno.h>
#include <rte_ether.h>
#include <rte_udp.h>
#include <rte_ip.h>
#include <sched.h>
#include <x86intrin.h>

#include <cerrno>
#include <chrono>
#include <csignal>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <unistd.h>
#include <iostream>
#include <string>
#include <thread>
#include <vector>

#include "intersection.h"
#include "word_to_docids.h"
#include "norman_userlib.h"

// From pcie.cpp. TODO(natre): De-duplicate.
static int get_hugepage_fd(const std::string path, size_t size) {
  int fd = open(path.c_str(), O_CREAT | O_RDWR, S_IRWXU);
  if (fd == -1) {
    std::cerr << "(" << errno
              << ") Problem opening huge page file descriptor" << std::endl;
    assert(false);
  }
  if (ftruncate(fd, (off_t) size)) {
    std::cerr << "(" << errno << ") Could not truncate huge page to size: "
              << size << std::endl;
    close(fd);
    unlink(path.c_str());
    assert(false);
  }
  return fd;
}

typedef struct {
  int alloc_idx;
  size_t length;
} tx_pending_request_t;

#define BUF_LEN 10000000

static volatile int keep_running = 1;
static volatile int setup_done = 0;

void int_handler(int signal __attribute__((unused))) { keep_running = 0; }

static word_t *process_buffer(word_t *buf,
                              const word_t word_cnt,
                              word_t *query_word_ids,
                              word_t **intersection_tmp,
                              word_t *const *word_to_docids) {
  word_t query_word_cnt = buf[0];
  const uint16_t query_len = (sizeof(word_t) + (
    query_word_cnt * sizeof(word_t)));

  const uint16_t max_buf_len = (1518 -
                                sizeof(struct rte_ether_hdr) -
                                sizeof(struct rte_ipv4_hdr) -
                                sizeof(struct rte_udp_hdr));

  if (unlikely(query_len > max_buf_len)) {
    printf("ERROR: received query_len > max_buf_len (%u > %u)\n",
           (uint32_t) query_len, max_buf_len);
  }
  if (unlikely(query_word_cnt > MAX_QUERY_WORDS)) {
    printf("ERROR: received query_word_cnt > MAX_QUERY_WORDS (%u > %u)\n",
           (uint32_t) query_word_cnt, MAX_QUERY_WORDS);
  }
  for (word_t i = 0; i < query_word_cnt; i++) {
    query_word_ids[i] = buf[1 + i];
    if (unlikely(query_word_ids[i] > word_cnt)) {
      printf("ERROR: received word_id > word_cnt (%u > %u)\n",
             (uint32_t) query_word_ids[i], (uint32_t) word_cnt);
    }
  }
  return search_words(query_word_ids, query_word_cnt,
                      word_to_docids, intersection_tmp);
}

int main(int argc, char** argv) {
  int result;
  uint64_t recv_bytes = 0;
  uint64_t nb_batches = 0;
  uint64_t nb_pkts = 0;

  int ret = rte_eal_init(argc, argv);
  if (ret < 0) {
    rte_exit(EXIT_FAILURE, "Error with EAL initialization\n");
  }

  argc -= ret;
  argv += ret;

  if (argc != 3) {
    std::cerr << "Usage: " << argv[0] << " core nb_queues"
              << std::endl;
    return 1;
  }

  int core_id = atoi(argv[1]);
  int nb_queues = atoi(argv[2]);

  uint32_t addr_offset = core_id * nb_queues;

  signal(SIGINT, int_handler);

  std::thread socket_thread = std::thread([&recv_bytes, addr_offset, nb_queues,
                                           &nb_batches, &nb_pkts] {
    uint32_t tx_pr_head = 0;
    uint32_t tx_pr_tail = 0;
    tx_pending_request_t* tx_pending_requests =
        new tx_pending_request_t[MAX_PENDING_TX_REQUESTS + 1];

    std::this_thread::sleep_for(std::chrono::seconds(1));
    int cpu_id = sched_getcpu(); // Wait a bit, then get CPU id
    std::cout << "Running socket on CPU " << cpu_id << std::endl;

    for (int i = 0; i < nb_queues; ++i) {
      // TODO(sadok) can we make this a valid file descriptor?
      std::cout << "Creating queue " << i << std::endl;
      int socket_fd = norman::socket(AF_INET, SOCK_DGRAM, nb_queues);

      if (socket_fd == -1) {
        std::cerr << "Problem creating socket (" << errno
                  << "): " << strerror(errno) << std::endl;
        exit(2);
      }

      std::cout << "Done creating queue " << i << std::endl;
    }

    // Create private copies of word mappings to avoid false sharing
    word_t *lcore_word_to_docids_bin = (
      (word_t *) malloc(sizeof(word_to_docids_bin)));

    memcpy(lcore_word_to_docids_bin, word_to_docids_bin,
           sizeof(word_to_docids_bin));

    word_t **lcore_word_to_docids = (
      (word_t **) malloc( word_to_docids_bin[0] * sizeof(word_t*)));

    // Scratch buffers and intermediate state
    word_t query_word_ids[MAX_QUERY_WORDS];
    word_t *intersection_tmp[2];
    for (int i = 0; i < 2; i++) {
      intersection_tmp[i] = (
        (word_t*) malloc((1 + MAX_INSERSECTION_DOCS) * sizeof(word_t)));
    }

    word_t word_cnt;
    load_docs(&word_cnt, lcore_word_to_docids, lcore_word_to_docids_bin);
    printf("CPU %u: Loaded %d words\n", cpu_id, (unsigned int) word_cnt);

    // TX managers
    uint8_t tx_alloc_rr_idx = 0;
    TXPacketQueueManager tx_manager{};
    const size_t txpd_size = kHugePageSize; // TX ringbuffer size
    const std::string txpd_hp_prefix = ("/mnt/huge/set-intersect:" +
      std::to_string(sched_getcpu()) + "_txpd");

    for (uint8_t i = 0; i < TXPacketQueueManager::kNumAllocators; i++) {
      auto txpd_hp_path = txpd_hp_prefix + std::to_string(i);
      int txpd_fd = get_hugepage_fd(txpd_hp_path, txpd_size);
      tx_manager.initialize(i, txpd_fd, kHugePageSize);
    }

    const uint16_t common_header_len = (
      sizeof(struct rte_ether_hdr) + sizeof(rte_ipv4_hdr) + sizeof(rte_udp_hdr));

    setup_done = 1;
    unsigned char* buf;
    while (keep_running) {
      int socket_fd;
      int recv_len =
          norman::recv_select(0, &socket_fd, (void**)&buf, BUF_LEN, 0);

      if (unlikely(recv_len < 0)) {
        std::cerr << "Error receiving" << std::endl;
        exit(4);
      }

      if (likely(recv_len > 0)) {
        int processed_bytes = 0;
        uint8_t* pkt = buf;
        int send_len = 0;

        uint64_t phys_addr = tx_manager.get_allocator(
          tx_alloc_rr_idx).get_alloc_paddr();

        while (processed_bytes < recv_len) {
          uint16_t pkt_len = norman::get_pkt_len(pkt);
          uint16_t nb_flits = (pkt_len - 1) / 64 + 1;
          uint16_t pkt_aligned_len = nb_flits * 64;

          // Compute set intersection
          word_t *req_payload = (word_t *) (pkt + common_header_len);
          word_t *result = process_buffer(req_payload, word_cnt, query_word_ids,
                                          intersection_tmp, lcore_word_to_docids);
          // Compute the response size
          const word_t intersection_size = result[0];
          const uint16_t response_data_len = (
            sizeof(word_t) + (intersection_size * sizeof(word_t)));

          const uint16_t response_len = (common_header_len + response_data_len);
          const uint16_t response_aligned_len = ((response_len - 1) / 64 + 1) * 64;

          // Construct the response
          uint8_t *response = (uint8_t *) tx_manager.allocate(
            tx_alloc_rr_idx, response_aligned_len);
          assert(likely(response != NULL)); // Sanity check

          rte_mov64(response, pkt); // First, copy over the original header
          struct rte_ether_hdr *l2_hdr = (struct rte_ether_hdr *) response;
          struct rte_ipv4_hdr *l3_hdr = (struct rte_ipv4_hdr *) (l2_hdr + 1);
          struct rte_udp_hdr *l4_hdr = (struct rte_udp_hdr *) (l3_hdr + 1);
          word_t *response_payload = (word_t *) (l4_hdr + 1);

          // Swap src/dst fields
          auto original_src_mac = l2_hdr->s_addr;
          l2_hdr->s_addr = l2_hdr->d_addr;
          l2_hdr->d_addr = original_src_mac;

          // Update length parameters
          uint16_t udp_len = response_data_len + sizeof(struct rte_udp_hdr);
          l4_hdr->dgram_len = rte_cpu_to_be_16(udp_len);

          uint16_t ip_len = udp_len + sizeof(struct rte_ipv4_hdr);
          l3_hdr->total_length = rte_cpu_to_be_16(ip_len);

          // Finally, update the response payload
          for (word_t i = 0; i <= intersection_size; i++) {
            response_payload[i] = result[i];
          }

          // Proceed to the next packet
          pkt += pkt_aligned_len;

          // Increment send and process byte count
          processed_bytes += pkt_aligned_len;
          send_len += response_aligned_len;
          ++nb_pkts;
        }

        ++nb_batches;
        recv_bytes += recv_len;
        norman::free_pkt_buf(socket_fd, recv_len);
        norman::send(socket_fd, (void*) phys_addr, send_len, 0);

        // TODO(sadok): This should be transparent to the app.
        // Save transmission request so that we can free the buffer once
        // it's complete.
        tx_pending_requests[tx_pr_tail].length = send_len;
        tx_pending_requests[tx_pr_tail].alloc_idx = tx_alloc_rr_idx;
        tx_pr_tail = (tx_pr_tail + 1) % (MAX_PENDING_TX_REQUESTS + 1);

        tx_alloc_rr_idx = ((tx_alloc_rr_idx + 1) %
                           TXPacketQueueManager::kNumAllocators);
      }

      uint32_t nb_tx_completions = norman::get_completions(0);

      // Free data that was already sent.
      for (uint32_t i = 0; i < nb_tx_completions; ++i) {
        tx_manager.deallocate(tx_pending_requests[tx_pr_head].alloc_idx,
                              tx_pending_requests[tx_pr_head].length);
        tx_pr_head = (tx_pr_head + 1) % (MAX_PENDING_TX_REQUESTS + 1);
      }
    }

    // TODO(sadok): it is also common to use the close() syscall to close a
    // UDP socket.
    for (int socket_fd = 0; socket_fd < nb_queues; ++socket_fd) {
      norman::print_sock_stats(socket_fd);
      norman::shutdown(socket_fd, SHUT_RDWR);
    }

    delete[] tx_pending_requests;

    free(lcore_word_to_docids);
    free(lcore_word_to_docids_bin);
    for (int i = 0; i < 2; i++) { free(intersection_tmp[i]); }
  });

  cpu_set_t cpuset;
  CPU_ZERO(&cpuset);
  CPU_SET(core_id, &cpuset);
  result = pthread_setaffinity_np(socket_thread.native_handle(), sizeof(cpuset),
                                  &cpuset);
  if (result < 0) {
    std::cerr << "Error setting CPU affinity" << std::endl;
    return 6;
  }

  while (!setup_done) continue;

  std::cout << "Starting..." << std::endl;

  while (keep_running) {
    uint64_t recv_bytes_before = recv_bytes;
    uint64_t nb_batches_before = nb_batches;

    std::this_thread::sleep_for(std::chrono::seconds(1));

    uint64_t delta_bytes = recv_bytes - recv_bytes_before;
    uint64_t delta_batches = nb_batches - nb_batches_before;
    std::cout << std::dec << delta_bytes * 8. / 1e6 << " Mbps  " << recv_bytes
              << " bytes  " << nb_batches << " batches  " << nb_pkts
              << " packets";

    if (delta_batches > 0) {
      std::cout << "  " << delta_bytes / delta_batches << " bytes/batch";
    }
    std::cout << std::endl;
  }

  std::cout << "Waiting for threads" << std::endl;

  socket_thread.join();

  return 0;
}
