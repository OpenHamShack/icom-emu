// SPDX-License-Identifier: MIT
// Synthetic reference only. The registered read permits M10K ROM inference.
module rom_w5 (
    input wire clk,
    input wire [10:0] addr,
    output reg [4:0] q
);
    reg [10:0] addr_reg;
    (* ramstyle = "M10K, no_rw_check" *) reg [4:0] mem [0:2047];

    initial $readmemh("init_w5.hex", mem);

    // Two sampled edges from addr to q; no enable or reset obscures inference.
    always @(posedge clk) begin
        addr_reg <= addr;
        q <= mem[addr_reg];
    end
endmodule
