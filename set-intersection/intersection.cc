#include "intersection.h"

#include <stdint.h>
#include <stdio.h>

word_t *search_words(word_t *query_word_ids, word_t query_word_cnt,
                     word_t * const *word_to_docids,
                     word_t **intersection_tmp) {
  word_t *intersection_res, *intermediate_res;
  word_t word_id_ofst = query_word_ids[0]-1;
  intersection_res = word_to_docids[word_id_ofst];

  for (word_t intersection_opr_cnt = 1; intersection_opr_cnt < query_word_cnt; intersection_opr_cnt++) {
    word_id_ofst = query_word_ids[intersection_opr_cnt]-1;
    intermediate_res = intersection_tmp[intersection_opr_cnt % 2];

    compute_intersection(intersection_res, word_to_docids[word_id_ofst], intermediate_res);
    intersection_res = intermediate_res;

    // Stop if the intersection is empty
    if (intersection_res[0] == 0) { break; }
  }

  return intersection_res;
}

void compute_intersection(const word_t *word_one, const word_t *word_two, word_t *result) {
  word_t word_one_size = word_one[0];
  word_t word_two_size = word_two[0];
  word_one++;
  word_two++;

  word_t i = 0, j = 0, k = 0;

  while( (i < word_one_size) && (j < word_two_size) ) {
    if (word_one[i] < word_two[j]) {
      i++;
    } else if (word_two[j] < word_one[i]) {
      j++;
    } else {
      result[1+k] = word_one[i];
      k++;
      i++;
      j++;
    }
  }
  result[0] = k;
}

void load_docs(word_t *word_cnt, word_t **word_to_docids, word_t *word_to_docids_bin) {
  *word_cnt = word_to_docids_bin[0];
  word_t *p = &word_to_docids_bin[1];
  for (word_t i = 0; i < *word_cnt; i++) {
    if (i % 40 == 0) printf("loaded %d words\n", (unsigned int) i);
    word_t *arr_size = p++;
    word_to_docids[i] = arr_size;
    // XXX load them into the cache
    for (word_t j = 1; j <= *arr_size; j++)
      if (word_to_docids[i][j] == 0)
        printf("DocID should not be zero.\n");;
    p += *arr_size;
  }
}
