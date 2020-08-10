-- DPDK Pktgen lua script

package.path = package.path ..";?.lua;test/?.lua;app/?.lua;"
-- require "Pktgen"

port_number = "0"
start_delay = 1000 -- ms
num_trials = 10
dst_mac = "00:00:00:00:00:01"
src_mac = "f4:52:140f:47:42"

-- Each of the files below must have a single number with the corresponding
-- parameter
rate_file = "rate.txt"
pkt_size_file = "pkt_size.txt"
duration_file = "duration.txt"

-- File functions adapted from http://lua-users.org/wiki/FileInputOutput
-- Return true if file exists and is readable.
function file_exists(file)
    local f = io.open(file, "rb")
    if f then
        f:close()
    end
    return f ~= nil
end

-- get all lines from a file, returns an empty 
-- list/table if the file does not exist
function lines_from(file)
    if not file_exists(file) then return {} end
        lines = {}
        for line in io.lines(file) do 
            lines[#lines + 1] = line
    end
    return lines
end

function read_value_from_file(file)
    local lines = lines_from(file)
    return tonumber(lines[1])
end

rate = read_value_from_file(rate_file)
pkt_size = read_value_from_file(pkt_size_file)
duration = read_value_from_file(duration_file)

pps_file = io.open("pps" .. pkt_size .. ".txt", "w")
bps_file = io.open("bps" .. pkt_size .. ".txt", "w")

-- pktgen.set(port_number, "count", count);

pktgen.cls()

pktgen.delay(1000)

pktgen.clear("all")
pktgen.reset("all")

pktgen.page("range")

pktgen.src_mac(port_number, "start", src_mac)
pktgen.src_mac(port_number, 'min', '00:00:00:00:00:00')
pktgen.src_mac(port_number, 'max', '00:00:00:00:00:00')
pktgen.src_mac(port_number, 'inc', '00:00:00:00:00:00')
pktgen.dst_mac(port_number, "start", dst_mac)
pktgen.dst_mac(port_number, 'min', '00:00:00:00:00:00')
pktgen.dst_mac(port_number, 'max', '00:00:00:00:00:00')
pktgen.dst_mac(port_number, 'inc', '00:00:00:00:00:00')


pktgen.src_ip(port_number, 'start', '192.168.0.1')
pktgen.src_ip(port_number, 'min', '192.168.0.1')
pktgen.src_ip(port_number, 'max', '192.168.0.254')
pktgen.src_ip(port_number, 'inc', '0.0.0.0')

pktgen.dst_ip(port_number, 'start', '192.168.1.1')
pktgen.dst_ip(port_number, 'min', '192.168.1.1')
pktgen.dst_ip(port_number, 'max', '192.168.1.254')
pktgen.dst_ip(port_number, 'inc', '0.0.0.0')

pktgen.ip_proto(port_number, 'udp')

pktgen.src_port('0', 'start', 8080);
pktgen.src_port('0', 'min', 8080);
pktgen.src_port('0', 'max', 8080);
pktgen.src_port('0', 'inc', 0);

pktgen.dst_port('0', 'start', 80);
pktgen.dst_port('0', 'min', 80);
pktgen.dst_port('0', 'max', 80);
pktgen.dst_port('0', 'inc', 0);

pktgen.pkt_size(port_number, "start", pkt_size)
pktgen.pkt_size(port_number, "inc", 0)
pktgen.pkt_size(port_number, "min", pkt_size)
pktgen.pkt_size(port_number, "max", pkt_size)

print("rate: " .. rate .. "; size: " .. pkt_size .. "; duration: " .. duration)

pktgen.set_range(port_number, "on")
pktgen.set(port_number, "rate", rate)

pktgen.delay(start_delay)

pktgen.start(port_number)
pktgen.delay(duration/2)

rate_stats = pktgen.portStats("all", "rate")[tonumber(port_number)]
pps = rate_stats.opackets
throughput = rate_stats.obytes * 8

pktgen.delay(duration/2)
rate_stats = pktgen.portStats("all", "rate")[tonumber(port_number)]
pps = (rate_stats.opackets - pps)/(duration/2)
throughput = (rate_stats.obytes * 8 - throughput)/(duration/2)

print("pps: " .. pps)
print("throughput: " .. throughput)
pps_file:write(pps, "\n")
bps_file:write(throughput, "\n")

pktgen.stop(port_number)

pps_file:close()
bps_file:close()

pktgen.delay(100)

pktgen.quit()
