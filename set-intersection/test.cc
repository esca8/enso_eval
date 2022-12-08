#include <random>
#include <stdio.h>
#include <stdlib.h>
#include <inttypes.h>
#include <iostream>

#include "intersection.h"
#include "word_to_docids.h"

double *generate_cdf(const word_t word_cnt,
                     word_t *const *word_to_docids) {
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

word_t get_word_id(const word_t word_cnt,
                   const double *cdf,
                   const double rand) {
  for (word_t id = 0; id < word_cnt; id++) {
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

  // Scratch buffers and intermediate state
  word_t query_word_ids[MAX_QUERY_WORDS];
  word_t *intersection_tmp[2];
  for (int i = 0; i < 2; i++) {
    intersection_tmp[i] = ((word_t*) malloc(
        (1 + MAX_INSERSECTION_DOCS) * sizeof(word_t)));
  }

  uint32_t num_cases = strtoul(argv[1], NULL, 10);
  for (uint32_t packet_idx = 0; packet_idx < num_cases; packet_idx++) {
    word_t query_word_cnt = 2 + (rand() % 3); // Choose 2-4 words

    for (word_t query_idx = 0; query_idx < query_word_cnt; query_idx++) {
      query_word_ids[query_idx] = get_word_id(word_cnt, cdf, dis(gen));
    }
    word_t *result = search_words(query_word_ids, query_word_cnt,
                                  word_to_docids, intersection_tmp);

    // Debug
    if (0) {
      std::cout << "Query count: " << (uint32_t) query_word_cnt << " [";
      for (word_t idx = 0; idx < query_word_cnt; idx++) {
        std::cout << (uint32_t) query_word_ids[idx] << ", ";
      }
      std::cout << "]" << std::endl;

      std::cout << "Intersection size: " << (uint32_t) result[0] << " [";
      for (word_t idx = 0; idx < result[0]; idx++) {
        std::cout << (uint32_t) result[1 + idx] << ", ";
      }
      std::cout << "]" << std::endl << std::endl;
    }
  }

  return 0;
}

