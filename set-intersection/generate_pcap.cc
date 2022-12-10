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

#include <arpa/inet.h>
#include <netinet/ether.h>
#include <netinet/ip.h>
#include <netinet/tcp.h>
#include <netinet/udp.h>
#include <pcap/pcap.h>
#include <sys/time.h>

#include <algorithm>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <random>
#include <string>
#include <vector>

#include "intersection.h"
#include "word_to_docids.h"

constexpr uint32_t kMaxPktSize = 1518;
constexpr char kDstMac[] = "b4:96:91:a4:02:e9";
constexpr char kSrcMac[] = "bb:bb:bb:bb:bb:bb";

double *generate_cdf(const word_t word_cnt,
                     word_t *const *word_to_docids) {
    double *cdf = new double[word_cnt]; // Retval

    uint32_t total_count = 0;
    double cumulative_frequency = 0;
    for (word_t idx = 0; idx < word_cnt; idx++) {
        total_count += word_to_docids[idx][0];
    }
    std::cout << "Total count is: " << total_count << std::endl;
    for (word_t idx = 0; idx < word_cnt; idx++) {
        cumulative_frequency += (
            (double) word_to_docids[idx][0]) / total_count;

        cdf[idx] = cumulative_frequency;
    }
    cdf[word_cnt - 1] = 1.0;
    return cdf;
}

word_t get_word_id(const word_t word_cnt,
                   const double *cdf,
                   const double rand) {
    for (word_t id = 0; id < word_cnt; id++) {
        if (rand < cdf[id]) { return id + 1; }
    }
    return word_cnt;
}

constexpr static uint32_t ip(uint8_t a, uint8_t b, uint8_t c, uint8_t d) {
  return (((uint32_t) a) << 24) | (((uint32_t) b) << 16) | (((uint32_t) c) << 8) |
         ((uint32_t) d);
}

int main(int argc, char const* argv[]) {
    if (argc != 3) {
        std::cerr << "Usage: " << argv[0] << " NUM_PACKETS OUTPUT_PCAP" << std::endl;
        exit(1);
    }
    // Load words
    word_t **word_to_docids = (word_t **) malloc(
        word_to_docids_bin[0] * sizeof(word_t*));

    word_t word_cnt;
    load_docs(&word_cnt, word_to_docids, word_to_docids_bin);
    printf("Loaded %d words\n", (uint32_t) word_cnt); // Debug: word count

    // Generate cdf
    double *cdf = generate_cdf(word_cnt, word_to_docids);

    // Randomness
    srand(time(NULL));
    std::random_device rd;
    std::mt19937 gen(rd());
    std::uniform_real_distribution<> dis(0, 1);

    const uint32_t num_packets = strtoul(argv[1], NULL, 10);
    const std::string output_pcap = argv[2];
    struct ether_addr dst_mac = *ether_aton(kDstMac);
    struct ether_addr src_mac = *ether_aton(kSrcMac);

    pcap_t* pd;
    pcap_dumper_t* pdumper;

    pd = pcap_open_dead(DLT_EN10MB, 65535);
    pdumper = pcap_dump_open(pd, output_pcap.c_str());
    struct timeval ts;
    ts.tv_sec = 0;
    ts.tv_usec = 0;
    uint8_t pkt[kMaxPktSize];
    memset(pkt, 0, kMaxPktSize);

    struct ether_header* l2_hdr = (struct ether_header*) &pkt;
    struct iphdr* l3_hdr = (struct iphdr*) (l2_hdr + 1);
    struct udphdr* l4_hdr = (struct udphdr*) (l3_hdr + 1);

    memcpy(&l2_hdr->ether_dhost, &dst_mac, sizeof(dst_mac));
    memcpy(&l2_hdr->ether_shost, &src_mac, sizeof(src_mac));

    l2_hdr->ether_type = htons(ETHERTYPE_IP);
    l3_hdr->ihl = 5;
    l3_hdr->version = 4;
    l3_hdr->tos = 0;
    l3_hdr->id = 0;
    l3_hdr->frag_off = 0;
    l3_hdr->ttl = 255;
    l3_hdr->protocol = IPPROTO_UDP;

    struct pcap_pkthdr pkt_hdr;
    pkt_hdr.ts = ts;

    uint32_t src_ip = ip(192, 168, 0, 0);
    uint32_t dst_ip = ip(192, 168, 0, 0);

    std::cout << "Generating pcap " << output_pcap << " with "
              << num_packets << " packets." << std::endl;

    for (size_t packet_idx = 0; packet_idx < num_packets; packet_idx++) {
        l3_hdr->daddr = htonl(dst_ip + (uint32_t) packet_idx);
        l3_hdr->saddr = htonl(src_ip + (uint32_t) packet_idx);

        word_t query_word_cnt = 2 + (rand() % 3);
        word_t *buf = (word_t *) (l4_hdr + 1);

        buf[0] = query_word_cnt;
        for (word_t query_idx = 0; query_idx < query_word_cnt; query_idx++) {
            buf[1 + query_idx] = get_word_id(word_cnt, cdf, dis(gen));
        }
        uint16_t query_len = (sizeof(word_t) + (query_word_cnt * sizeof(word_t)));
        uint16_t l4_len = sizeof(struct udphdr) + query_len;
        l4_hdr->len = htons(l4_len);

        uint16_t l3_len = sizeof(struct iphdr) + l4_len;
        l3_hdr->tot_len = htons(l3_len);

        uint16_t l2_len = sizeof(struct ether_header) + l3_len + 4;
        uint16_t aligned_l2_len = std::max(l2_len, (uint16_t) 64);
        pkt_hdr.len = aligned_l2_len;
        pkt_hdr.caplen = aligned_l2_len;

        // Recompute and set L3 length based on ethernet size
        l3_len = aligned_l2_len - sizeof(struct ether_header) - 4;
        l3_hdr->tot_len = htons(l3_len);

        ++(ts.tv_usec);
        pcap_dump((u_char*) pdumper, &pkt_hdr, pkt);
    }

    pcap_close(pd);
    pcap_dump_close(pdumper);

    // Deallocate resources
    free(word_to_docids);
    delete [] cdf;

    return 0;
}
