#ifndef __INTERSECTION_H__
#define __INTERSECTION_H__

#include <stdint.h>

typedef uint8_t word_t;

#define MAX_QUERY_WORDS 8
#define MAX_INSERSECTION_DOCS 64

// This program uses variable sized arrays. The size of the array is stored in
// the first element of the array.

// Source:
// https://github.com/wenischlab/MicroSuite/blob/master/src/SetAlgebra/intersection_service/src/intersection.cc
void compute_intersection(const word_t *word_one,
                          const word_t *word_two,
                          word_t *result);

word_t *search_words(word_t *query_word_ids, word_t query_word_cnt,
                     word_t * const *word_to_docids, word_t **intersection_tmp);

void load_docs(word_t *word_cnt, word_t **word_to_docids,
               word_t *word_to_docids_bin);

#endif // __INTERSECTION_H__
