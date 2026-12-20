import { main } from "./runner.js";
import "./live.js";

process.exitCode = await main(process.argv.slice(2));
