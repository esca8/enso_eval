
# CXX flags
add_compile_options(-m64 -O3 -march=native -g -pedantic-errors
                    -Wall -Wextra -Werror -Wno-pedantic)

# dpdk
include_directories(${dpdk_INCLUDE_DIRS})
set(RTE_TARGET x86_64-native-linuxapp-gcc)
link_libraries(${dpdk_LIBRARIES})

# Includes
include_directories(.)
include_directories(../../../norman/software)

# Norman
# FIXME(sadok): Should not be using relative path here.
link_libraries("${CMAKE_CURRENT_SOURCE_DIR}/../../../norman/software/norman/libnorman.a")
link_libraries(pthread)

add_executable(
    dpdk_maglev
    dpdk_maglev.cpp
)

add_executable(
    norman_maglev
    norman_maglev.cpp
)

add_executable(
    test_maglev
    test_maglev.cpp
)
