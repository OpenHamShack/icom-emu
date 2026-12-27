// SPDX-License-Identifier: MIT
// Synthetic reference only. The registered read permits M10K ROM inference.
module rom_w1 (
    input wire clk,
    input wire [12:0] addr,
    output reg [0:0] q
);
    reg [12:0] addr_reg;
    (* ramstyle = "M10K, no_rw_check" *) reg [0:0] mem [0:8191];

    initial $readmemh("init_w1.hex", mem);

    // Two sampled edges from addr to q; no enable or reset obscures inference.
    always @(posedge clk) begin
        addr_reg <= addr;
        q <= mem[addr_reg];
    end
endmodule
