#include <random>
#include <stdio.h>
#include <stdlib.h>
#include <inttypes.h>
#include <iostream>

#include "intersection.h"
#include "word_to_docids.h"

double *generate_cdf(const uint32_t word_cnt,
                     uint32_t *const *word_to_docids) {
  double *cdf = new double[word_cnt]; // Retval

  uint32_t total_count = 0;
  double cumulative_frequency = 0;
  for (size_t idx = 0; idx < word_cnt; idx++) {
    total_count += word_to_docids[idx][0];
  }
  std::cout << "Total count is: " << total_count << std::endl;
  for (size_t idx = 0; idx < word_cnt; idx++) {
    cumulative_frequency += (
        (double) word_to_docids[idx][0]) / total_count;

    cdf[idx] = cumulative_frequency;
  }
  cdf[word_cnt - 1] = 1.0;
  return cdf;
}

uint32_t get_word_id(const uint32_t word_cnt,
                     const double *cdf,
                     const double rand) {
  for (uint32_t id = 0; id < word_cnt; id++) {
    if (rand < cdf[id]) { return id + 1; }
  }
  return word_cnt;
}

int main(int argc, char **argv) {
  if (argc != 2) {
    std::cerr << "Usage: " << argv[0] << " NUM_CASES" << std::endl;
    exit(1);
  }
  // Load words
  uint32_t **word_to_docids = (uint32_t **) malloc(
      word_to_docids_bin[0] * sizeof(uint32_t*));

  uint32_t word_cnt;
  load_docs(&word_cnt, word_to_docids, word_to_docids_bin);
  printf("Loaded %d words\n", word_cnt); // Debug: word count

  // Generate cdf
  double *cdf = generate_cdf(word_cnt, word_to_docids);

  // Randomness
  srand(time(NULL));
  std::random_device rd;
  std::mt19937 gen(rd());
  std::uniform_real_distribution<> dis(0, 1);

  // Scratch buffers and intermediate state
  uint32_t query_word_ids[MAX_QUERY_WORDS];
  uint32_t *intersection_tmp[2];
  for (int i = 0; i < 2; i++) {
    intersection_tmp[i] = ((uint32_t*) malloc(
        (1 + MAX_INSERSECTION_DOCS) * sizeof(uint32_t)));
  }

  uint32_t num_cases = strtoul(argv[1], NULL, 10);
  for (size_t packet_idx = 0; packet_idx < num_cases; packet_idx++) {
    uint16_t query_word_cnt = 2 + (rand() % 3); // Choose 2-4 words

    for (uint16_t query_idx = 0; query_idx < query_word_cnt; query_idx++) {
      uint32_t word_id = get_word_id(word_cnt, cdf, dis(gen));
      query_word_ids[query_idx] = (uint64_t) word_id;
    }
    uint32_t *result = search_words(query_word_ids, query_word_cnt,
                                    word_to_docids, intersection_tmp);

    // Debug
    if (0) {
      std::cout << "Query count: " << query_word_cnt << " [";
      for (uint16_t idx = 0; idx < query_word_cnt; idx++) {
        std::cout << query_word_ids[idx] << ", ";
      }
      std::cout << "]" << std::endl;

      std::cout << "Intersection size: " << result[0] << " [";
      for (uint16_t idx = 0; idx < result[0]; idx++) {
        std::cout << result[1 + idx] << ", ";
      }
      std::cout << "]" << std::endl << std::endl;
    }
  }

  return 0;
}

