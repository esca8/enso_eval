#ifndef __INTERSECTION_H__
#define __INTERSECTION_H__

#include <stdint.h>

#define MAX_QUERY_WORDS 8
#define MAX_INSERSECTION_DOCS 64

// This program uses variable sized arrays. The size of the array is stored in
// the first element of the array.

// Source:
// https://github.com/wenischlab/MicroSuite/blob/master/src/SetAlgebra/intersection_service/src/intersection.cc
void compute_intersection(const uint32_t *word_one,
                          const uint32_t *word_two,
                          uint32_t *result);

uint32_t *search_words(uint32_t *query_word_ids, uint32_t query_word_cnt,
                       uint32_t * const *word_to_docids, uint32_t **intersection_tmp);

void load_docs(uint32_t *word_cnt, uint32_t **word_to_docids,
               uint32_t *word_to_docids_bin);

#endif // __INTERSECTION_H__
