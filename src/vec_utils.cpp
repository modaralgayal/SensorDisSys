#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>
#include <sstream>
#include "vec_utils.h"


std::vector<double> calc_lambda_running_sum (std::vector<double> payload,
    std::vector<double> m_weights, double step_size) {

    if (payload.size() != m_weights.size()) {
        throw std::invalid_argument("payload has " + std::to_string(payload.size())
                                    + " weights, expected " + std::to_string(m_weights.size()));
    }

    for (size_t i = 0; i < m_weights.size(); i++) {
        m_weights[i] += step_size * (payload[i] - m_weights[i]);
    }

    return m_weights;
}

double sum_elements(std::vector<double> vec) {

    try
    {
        double sum = 0;
        for (auto val : vec) {
            sum += val;
        }
        return sum;
    }
    catch(const std::exception& e)
    {
        std::cerr << e.what() << " Error in sum_elements" << '\n';
    }
    return 0;
}

std::vector<double> convert_to_vec (std::string& payl) {

        try
        {

            if (payl.size() <= 2) {
                return {};
            }

            std::vector<double> newVec;
            std::stringstream ss(payl);
            std::string token;


            while(std::getline(ss, token, ',')) {
                const std::string trim_chars = " \t\r\n[]";
                size_t start = token.find_first_not_of(trim_chars);
                if (start == std::string::npos) continue;
                size_t last = token.find_last_not_of(trim_chars);
                token = token.substr(start, last-start+1);

                newVec.push_back(std::stod(token));
            }

            return newVec;
        }
        catch(const std::exception& e)
        {
            std::cerr << e.what() << " Error in convert_to_vec" << '\n';
        }
        return {};
    };
