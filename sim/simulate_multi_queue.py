#!/usr/bin/env python3

import itertools
import sys

import matplotlib.pyplot as plt

from collections import defaultdict, deque, OrderedDict

from scapy.all import IP, TCP, UDP, rdpcap, wrpcap, Ether, Raw, PacketList

BUF_SIZE = 8192  # Size of the unified ring buffer (in number of flits)
MAX_BATCH_SIZE = BUF_SIZE / 2  # In number of flits
MTU = 24  # Maximum packet size (in number of flits)
INIT_BATCH_SIZE = MTU  # In number of flits
CLK_FREQ = 400  # MHz


class Packet:
    def __init__(self, raw_pkt: Ether):
        self.raw_pkt = raw_pkt
        self.len = raw_pkt[IP].len + 18
        self.nb_flits = int((self.len - 1) / 64) + 1
        self.flow_id = (
            raw_pkt[IP].src,
            raw_pkt[IP].dst,
            raw_pkt[TCP].sport,
            raw_pkt[TCP].dport,
        )


class QueueManager:
    def __init__(self):
        pass

    def insert_pkt(self, pkt: Packet) -> bool:
        raise NotImplementedError("Must implement insert_pkt")

    def consume_batch(self) -> (list, int):
        # Should return a tuple with a batch of packets and the number of flits
        raise NotImplementedError("Must implement consume_batch")

    def print_stats(self):
        pass


class SingleQueue(QueueManager):
    """Design that only merges same-flow packets that arrive back to back."""

    def __init__(self, merge: bool, *args, buf_size=BUF_SIZE, **kwargs):
        super().__init__(*args, **kwargs)
        self.merge = merge
        self.buf_size = buf_size
        self._pkt_queue = deque()
        self._buf_occup = 0

    def insert_pkt(self, pkt: Packet) -> bool:
        if (self._buf_occup + pkt.nb_flits) >= self.buf_size:
            return False

        self._buf_occup += pkt.nb_flits

        if (
            len(self._pkt_queue) < 3
            or not self.merge
            or self._pkt_queue[-1][0].flow_id != pkt.flow_id
        ):
            self._pkt_queue.append([pkt])
        else:
            # merge to last batch
            self._pkt_queue[-1].append(pkt)

        return True

    def consume_batch(self) -> (list, int):
        if self._buf_occup == 0:
            return ([], 0)

        batch = self._pkt_queue.popleft()
        batch_size = sum(p.nb_flits for p in batch)
        self._buf_occup -= batch_size

        return (batch, batch_size)

    def print_stats(self):
        pass


class SingleQueueBatchGaps(QueueManager):
    """Design where we leave a gap to be filled by same-flow packets"""

    def __init__(
        self,
        max_nb_hot_queues,
        *args,
        buf_size=BUF_SIZE,
        init_batch_size=INIT_BATCH_SIZE,
        adapt_batch=True,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.buf_size = buf_size
        self.init_batch_size = init_batch_size
        self.adapt_batch = adapt_batch
        self._pkt_queue = deque()
        self._buf_occup = 0
        self.queue_eviction_count = 0

        self._hot_queues = OrderedDict()
        self.max_nb_hot_queues = max_nb_hot_queues

        if init_batch_size < MTU:
            raise RuntimeError("Batch must fit MTU-size packets")

        def get_new_queue_state():
            return {
                "batch_size": init_batch_size,
            }

        self.queue_states = defaultdict(get_new_queue_state)

    def insert_pkt(self, pkt: Packet) -> bool:
        if pkt.flow_id in self._hot_queues:
            self._hot_queues.move_to_end(pkt.flow_id)

            # Not safe to insert packets to existing batches unless there are
            # at least 3 batches in the queue
            if len(self._pkt_queue) >= 3:
                hot_queue_state = self._hot_queues[pkt.flow_id]

                # Check if packet fits in last batch
                if (
                    hot_queue_state["nb_flits"] + pkt.nb_flits
                ) <= hot_queue_state["max_nb_flits"]:
                    batch = hot_queue_state["batch"]
                    batch.append(pkt)
                    hot_queue_state["nb_flits"] += pkt.nb_flits
                    return True

                # Packet does not fit, double queue batch size
                if self.adapt_batch:
                    queue_state = self.queue_states[pkt.flow_id]
                    queue_state["batch_size"] = min(
                        MAX_BATCH_SIZE, 2 * queue_state["batch_size"]
                    )

        elif len(self._hot_queues) == self.max_nb_hot_queues:
            # Evict a hot queue (use LRU for now)
            self._hot_queues.popitem(last=False)
            self.queue_eviction_count += 1

        # We always need at least one free flit
        free_flits = self.buf_size - self._buf_occup - 1

        if pkt.nb_flits + 1 > free_flits:  # +1 for metadata
            return False

        # Insert new batch and update hot queue
        # The beginning of each batch contains metadata about it, we account
        # for the extra-flit overhead

        # +1 for metadata
        batch_size = self.queue_states[pkt.flow_id]["batch_size"] + 1
        max_nb_flits = min(batch_size, free_flits)

        batch = [pkt]
        self._pkt_queue.append({"batch": batch, "max_nb_flits": max_nb_flits})

        self._hot_queues[pkt.flow_id] = {
            "batch": batch,
            "nb_flits": pkt.nb_flits + 1,  # +1 for metadata
            "max_nb_flits": max_nb_flits,
        }
        self._buf_occup += max_nb_flits

        return True

    def consume_batch(self) -> (list, int):
        if self._buf_occup == 0:
            return ([], 0)

        batch_entry = self._pkt_queue.popleft()
        batch = batch_entry["batch"]
        max_nb_flits = batch_entry["max_nb_flits"]
        self._buf_occup -= max_nb_flits

        batch_size = sum(p.nb_flits for p in batch)

        flow_id = batch[0].flow_id
        queue_state = self.queue_states[flow_id]

        # Too much space left, reduce queue batch size if possible
        if self.adapt_batch and (batch_size < queue_state["batch_size"] / 2):
            queue_state["batch_size"] = max(
                self.init_batch_size, queue_state["batch_size"] / 2
            )

        # Batch is from a hot queue, remove from hot queues
        if (flow_id in self._hot_queues) and (
            batch is self._hot_queues[flow_id]["batch"]
        ):
            del self._hot_queues[flow_id]

        return (batch, batch_size)

    def print_stats(self):
        print("Queue eviction count:", self.queue_eviction_count)


class MultiQueue(QueueManager):
    pass


def run_simulation(
    input_pcap: PacketList, queue_manager: QueueManager, dma_overhead
):
    # Ignore non-TCP packets
    pkt_gen = (Packet(p) for p in input_pcap if p.haslayer(TCP))

    next_pkt_in_cycle = None
    next_batch_out_cycle = None

    last_input_cycle = None
    last_output_cycle = None

    aggregate_batch_size = 0
    nb_batches = 0
    backpressure_cnt = 0
    nb_output_bytes = 0

    # If simulation performance becomes a problem we can use events instead
    # of going through every clock cycle
    for clk in itertools.count():
        # Input
        if clk == next_pkt_in_cycle:
            if queue_manager.insert_pkt(pkt):
                next_pkt_in_cycle = None
            else:
                backpressure_cnt += 1
                next_pkt_in_cycle += 1

        if next_pkt_in_cycle is None:
            pkt = next(pkt_gen, None)
            if pkt is None:
                # No more packets
                next_pkt_in_cycle = -1
                last_input_cycle = clk
            else:
                # Assume it takes one clock per flit to input a packet
                next_pkt_in_cycle = clk + pkt.nb_flits

        # Output
        if clk == next_batch_out_cycle:
            next_batch_out_cycle = None

        if next_batch_out_cycle is None:
            batch, batch_size = queue_manager.consume_batch()
            if len(batch) > 0:
                next_batch_out_cycle = clk + batch_size + dma_overhead
                aggregate_batch_size += batch_size
                nb_output_bytes += sum(p.len for p in batch)
                nb_batches += 1
            elif last_input_cycle is not None:
                last_output_cycle = clk
                break

    mean_batch_size = aggregate_batch_size / nb_batches
    sim_duration = last_output_cycle / (CLK_FREQ * 1e6)  # seconds
    mean_out_throughput = nb_output_bytes * 8 / sim_duration * 1e-9  # Gbps
    print("mean batch size:", aggregate_batch_size / nb_batches)
    print("number of output bytes:", nb_output_bytes)
    print("mean output throughput (bps):", mean_out_throughput)
    print("last input cycle:", last_input_cycle)
    print("last output cycle:", last_output_cycle)
    print("backpressure count:", backpressure_cnt)
    queue_manager.print_stats()
    return mean_batch_size, mean_out_throughput


def main():
    if len(sys.argv) != 2:
        print(f"Usage {sys.argv[0]} pcap_file")
        return 1

    pcap_name = sys.argv[1]
    pcap_list = rdpcap(pcap_name)

    nb_hot_queues = [1, 2, 4, 8, 16, 32, 64]
    dma_overheads = [1, 2, 4, 8, 16]

    for dma_overhead in dma_overheads:
        single_queue_batch_sizes = []
        single_queue_merge_batch_sizes = []
        single_queue_fixed_batch_gaps_batch_sizes = defaultdict(list)
        single_queue_batch_gaps_batch_sizes = []

        single_queue_throughputs = []
        single_queue_merge_throughputs = []
        single_queue_fixed_batch_gaps_throughputs = defaultdict(list)
        single_queue_batch_gaps_throughputs = []
        fig_name = f"dma_over-{dma_overhead}.pdf"

        print(f"single queue no merge (DMA overhead: {dma_overhead})")
        queue_manager = SingleQueue(False)
        mean_batch_size, mean_out_throughput = run_simulation(
            pcap_list, queue_manager, dma_overhead
        )
        single_queue_batch_sizes = [mean_batch_size] * len(nb_hot_queues)
        single_queue_throughputs = [mean_out_throughput] * len(nb_hot_queues)

        print(f"\nsingle queue with merge (DMA overhead: {dma_overhead})")
        queue_manager = SingleQueue(True)
        mean_batch_size, mean_out_throughput = run_simulation(
            pcap_list, queue_manager, dma_overhead
        )
        single_queue_merge_batch_sizes = [mean_batch_size] * len(nb_hot_queues)
        single_queue_merge_throughputs = [mean_out_throughput] * len(
            nb_hot_queues
        )

        print(f"\nqueue with batch gaps (DMA overhead: {dma_overhead})")
        for max_nb_hot_queues in nb_hot_queues:
            print(f"- max nb hot queues: {max_nb_hot_queues}")
            # TODO sweep number of hot queues
            queue_manager = SingleQueueBatchGaps(max_nb_hot_queues)
            mean_batch_size, mean_out_throughput = run_simulation(
                pcap_list, queue_manager, dma_overhead
            )
            single_queue_batch_gaps_batch_sizes.append(mean_batch_size)
            single_queue_batch_gaps_throughputs.append(mean_out_throughput)

        print(f"\nqueue with fixed batch gaps (DMA overhead: {dma_overhead})")
        for batch_size in [1, 2, 4, 8, 16, 32]:  # in MTUs
            batch_size *= MTU
            for max_nb_hot_queues in nb_hot_queues:
                print(f"- max nb hot queues: {max_nb_hot_queues}")
                # TODO sweep number of hot queues
                queue_manager = SingleQueueBatchGaps(
                    max_nb_hot_queues,
                    init_batch_size=batch_size,
                    adapt_batch=False,
                )
                mean_batch_size, mean_out_throughput = run_simulation(
                    pcap_list, queue_manager, dma_overhead
                )
                single_queue_fixed_batch_gaps_batch_sizes[batch_size].append(
                    mean_batch_size
                )
                single_queue_fixed_batch_gaps_throughputs[batch_size].append(
                    mean_out_throughput
                )

        fig, ax = plt.subplots()
        ax.plot(nb_hot_queues, single_queue_batch_sizes, label="Simple queue")
        ax.plot(
            nb_hot_queues,
            single_queue_merge_batch_sizes,
            label="Simple w/ merge",
        )
        for (
            batch_size,
            values,
        ) in single_queue_fixed_batch_gaps_batch_sizes.items():
            ax.plot(
                nb_hot_queues,
                values,
                label=f"Queue w/ batch gaps (fixed={batch_size})",
            )
        ax.plot(
            nb_hot_queues,
            single_queue_batch_gaps_batch_sizes,
            label="Queue w/ batch gaps (adaptive)",
        )

        ax.set_xlabel("Number of hot queues")
        ax.set_ylabel("Mean batch size (# flits)")

        plt.legend()
        plt.savefig("batch-" + fig_name)
        plt.close()

        fig, ax = plt.subplots()
        ax.plot(nb_hot_queues, single_queue_batch_sizes, label="Simple queue")
        ax.plot(
            nb_hot_queues,
            single_queue_merge_batch_sizes,
            label="Simple w/ merge",
        )
        for (
            batch_size,
            values,
        ) in single_queue_fixed_batch_gaps_batch_sizes.items():
            ax.plot(
                nb_hot_queues,
                values,
                label=f"Queue w/ batch gaps (fixed={batch_size})",
            )
        ax.plot(
            nb_hot_queues,
            single_queue_batch_gaps_batch_sizes,
            label="Queue w/ batch gaps (adaptive)",
        )

        ax.set_xlabel("Number of hot queues")
        ax.set_ylabel("Goodput (Gbps)")

        plt.legend()
        plt.savefig("throughput-" + fig_name)
        plt.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
