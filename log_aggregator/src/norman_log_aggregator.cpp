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
#include <rte_ip.h>
#include <sched.h>
#include <x86intrin.h>

#include <cerrno>
#include <chrono>
#include <csignal>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <string>
#include <thread>
#include <vector>

#include "log_aggregator.hpp"

typedef struct {
  int socket_fd;
  size_t length;
} tx_pending_request_t;

#define BUF_LEN 10000000

static volatile int keep_running = 1;
static volatile int setup_done = 0;

void int_handler(int signal __attribute__((unused))) { keep_running = 0; }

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

  if (argc != 5) {
    std::cerr << "Usage: " << argv[0]
              << " core nb_queues regex_filename nb_streams" << std::endl;
    return 1;
  }

  int core_id = atoi(argv[1]);
  int nb_queues = atoi(argv[2]);
  std::string regex_filename = argv[3];
  uint32_t nb_streams = atoi(argv[4]);

  uint32_t addr_offset = core_id * nb_queues;

  signal(SIGINT, int_handler);

  std::thread socket_thread =
      std::thread([&recv_bytes, addr_offset, nb_queues, &nb_batches, &nb_pkts,
                   &nb_streams, &regex_filename] {
        tx_pending_request_t* tx_pending_requests =
            new tx_pending_request_t[MAX_PENDING_TX_REQUESTS + 1];

        std::this_thread::sleep_for(std::chrono::seconds(1));

        std::cout << "Running socket on CPU " << sched_getcpu() << std::endl;

        for (int i = 0; i < nb_queues; ++i) {
          // TODO(sadok) can we make this a valid file descriptor?
          std::cout << "Creating queue " << i << std::endl;
          int socket_fd = norman::socket(AF_INET, SOCK_DGRAM, nb_queues);

          if (socket_fd == -1) {
            std::cerr << "Problem creating socket (" << errno
                      << "): " << strerror(errno) << std::endl;
            exit(2);
          }

          struct sockaddr_in addr;
          memset(&addr, 0, sizeof(addr));

          uint32_t ip_address = ntohl(inet_addr("192.168.0.0"));
          ip_address += addr_offset + i;

          addr.sin_family = AF_INET;
          addr.sin_addr.s_addr = htonl(ip_address);
          addr.sin_port = htons(80);

          if (norman::bind(socket_fd, (struct sockaddr*)&addr, sizeof(addr))) {
            std::cerr << "Problem binding socket (" << errno
                      << "): " << strerror(errno) << std::endl;
            exit(3);
          }

          std::cout << "Done creating queue " << i << std::endl;
        }

        LogAggregator log_aggregator(regex_filename, nb_streams);
        int ret = log_aggregator.setup();
        if (ret) {
          std::cerr << "Issue setting up log aggregator: \""
                    << rte_strerror(ret) << "\"" << std::endl;
          exit(3);
        }

        setup_done = 1;

        unsigned char* buf;
        uint64_t nb_matches = 0;

        while (keep_running) {
          int socket_fd;
          int recv_len =
              norman::recv_select(0, &socket_fd, (void**)&buf, BUF_LEN, 0);

          if (unlikely(recv_len < 0)) {
            std::cerr << "Error receiving" << std::endl;
            exit(4);
          }

          if (likely(recv_len > 0)) {
            nb_matches += log_aggregator.lookup(buf, recv_len, socket_fd);

            ++nb_batches;
            recv_bytes += recv_len;

            norman::free_pkt_buf(socket_fd, recv_len);
          }
        }

        std::cout << "Total matches: " << nb_matches << std::endl;

        // TODO(sadok): it is also common to use the close() syscall to close a
        // UDP socket.
        for (int socket_fd = 0; socket_fd < nb_queues; ++socket_fd) {
          norman::print_sock_stats(socket_fd);
          norman::shutdown(socket_fd, SHUT_RDWR);
        }

        delete[] tx_pending_requests;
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
